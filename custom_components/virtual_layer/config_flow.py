"""Config flow for Virtual Layer."""

from __future__ import annotations

import ast
import copy
import inspect
import json
import logging
import math
import re
import uuid
from collections.abc import Collection, Mapping
from enum import Enum
from functools import wraps
from importlib import import_module
from typing import Any

import homeassistant.helpers.config_validation as cv
import homeassistant.helpers.device_registry as dr
import homeassistant.helpers.entity_registry as er
import voluptuous as vol
import yaml
from homeassistant import config_entries, exceptions
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.components.alarm_control_panel import AlarmControlPanelEntityFeature
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.humidifier import HumidifierEntityFeature
from homeassistant.components.lawn_mower import LawnMowerEntityFeature
from homeassistant.components.lock import LockEntityFeature
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.siren import SirenEntityFeature
from homeassistant.components.sensor.const import (
    DEVICE_CLASS_UNITS,
    UNIT_CONVERTERS as SENSOR_UNIT_CONVERTERS,
)
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.components.valve import ValveEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntityFeature
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    CONF_ICON,
    CONF_PLATFORM,
    CONF_UNIT_OF_MEASUREMENT,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.template import Template, TemplateError
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .binary_options import detection_minutes
from .presence_fusion.flow import FusionFlow
from .patrol_flow import PatrolFlow, camera_choices as patrol_camera_choices
from .meter_flow import MeterFlow, meter_form
from . import air_quality_options as aq_options
from . import unit_history
from . import meter
from .sensor_units import is_compatible_device_class_unit
from .dawarich import DawarichClient, DawarichError, normalize_config as normalize_dawarich_config
from .local_presence import DEFAULTS as LOCAL_PRESENCE_DEFAULTS, normalize as normalize_local_presence
from .cfg import (
    _platform_command_names,
    _rename_meta_data,
    make_entity_key,
)
from . import boiler_control as bc
from . import setpoint_compensation as sc
from .climate_options import (
    CLIMATE_CURRENT_MODE_FIELDS,
    CLIMATE_FORM_FIELDS,
    CLIMATE_MODE_LIST_FIELDS,
    CLIMATE_SCALAR_FORM_FIELDS,
    extract_climate_options,
    migrate_legacy_climate_attributes,
)
from .const import *
from .device_metadata import configuration_url_or_none, valid_parent_device
from .frigate_source import frigate_camera_stream_url
from .entity import (
    pull_interval_seconds,
    VirtualEntity,
    nonnegative_int,
    positive_tick,
    repair_legacy_enum_template,
    repair_legacy_template_data,
)
from .fan_options import (
    FAN_FORM_FIELDS,
    FAN_MODE_LIST_FIELD,
    FAN_NATIVE_ATTRIBUTE_FIELDS,
    extract_fan_options,
    manual_preset_mode,
    MANUAL_PRESET_PRIORITY,
    migrate_legacy_fan_attributes,
    source_preset_action,
)
from .mode_commands import MODE_COMMANDS, SOURCE_MODE_COMMANDS, source_mode_action
from .humidifier_options import (
    HUMIDIFIER_CURRENT_MODE_FIELD,
    HUMIDIFIER_FORM_FIELDS,
    HUMIDIFIER_MODE_LIST_FIELD,
    extract_humidifier_options,
    migrate_legacy_humidifier_attributes,
)
from .polygon import parse_geojson_zones
from .geojson_catalog import CATALOG_IDS, async_get_catalog, catalog_choices
from .matterbridge_controls import (
    CONF_MATTERBRIDGE_CONTROL_LABEL,
    CONF_MATTERBRIDGE_CONTROLS_ENABLED,
    DEFAULT_CONTROL_LABEL,
    control_label,
)

_LOGGER = logging.getLogger(__name__)

# matterbridge-hass maps media players to Basic Video Player/Keypad Input. It
# also consumes mute/volume-step features for Virtual Control Label switches.
MATTERBRIDGE_MEDIA_PLAYER_FEATURE_MASK = int(
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
)


class _StrictYamlLoader(yaml.SafeLoader):
    """Safe YAML loader which preserves the form's one-key/one-value contract."""

    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as err:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found an unhashable key",
                    key_node.start_mark,
                ) from err
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


CONF_ACTION = "action"
CONF_ADD_FIRST_ENTITY = "add_first_entity"
CONF_ATTRIBUTE_SOURCES_JSON = "attribute_sources_json"
CONF_ATTRIBUTES_JSON = "attributes_json"
CONF_ATTRIBUTE_TEMPLATES_JSON = "attribute_templates_json"
CONF_NATIVE_TEMPLATES_JSON = "native_templates_json"
CONF_NATIVE_VALUE_TEMPLATES = "native_value_templates"
CONF_CLIMATE_TEMPERATURE_STEP_INPUT = "climate_temperature_step"
CONF_DEVICE_DETAILS = "device_details"
CONF_ADVANCED_SETTINGS = "advanced_settings"
CONF_DOMAIN_SETTINGS = "domain_settings"
CONF_MATTER_LIGHT_TYPE = "matter_light_type"
CONF_MATTER_AIR_QUALITY = "matter_air_quality"
CONF_COMMAND_ACTIONS_JSON = "command_actions_json"
CONF_DEVICE_NAME = "device_name"
CONF_DEVICE_ID = "device_id"
CONF_DEVICE_MANUFACTURER = "device_manufacturer"
CONF_DEVICE_MODEL = "device_model"
CONF_DEVICE_SW_VERSION = "device_sw_version"
CONF_DEVICE_CONFIGURATION_URL = "device_configuration_url"
CONF_DOMAIN_OPTIONS_JSON = "domain_options_json"
CONF_EVENT_HOOKS_JSON = "event_hooks_json"
CONF_DEVICE_HW_VERSION = "device_hw_version"
CONF_DEVICE_SERIAL_NUMBER = "device_serial_number"
CONF_DEVICE_SUGGESTED_AREA = "device_suggested_area"
CONF_DEVICE_VIA_DEVICE_ID = "device_via_device_id"
CONF_ENTITY_NAME = "entity_name"
CONF_ENTITY_KEY = "entity_key"
CONF_ENTITY_KEYS = "entity_keys"
CONF_CONFIRM_REGENERATE_ENTITY_IDS = "confirm_regenerate_entity_ids"
CONF_MANAGED_DEVICE_NAME = "managed_device_name"
CONF_REFERENCE_ENTITY_ID = "reference_entity_id"
CONF_TARGET_ENTITY_TYPE = "target_entity_type"
CONF_SENSOR_CONVERSION = "sensor_conversion"
CONF_SENSOR_AGGREGATION = "sensor_aggregation"
CONF_SENSOR_SOURCE_CONVERSION_PREFIX = "sensor_source_conversion_"
CONF_HELPER_UPDATE_MODE = "helper_update_mode"
CONF_USE_TEMPLATE_HELPER = "use_template_helper"
CONF_MATTER_FAN_LOW_LEVEL = "matter_fan_low_level"
CONF_MATTER_FAN_MEDIUM_LEVEL = "matter_fan_medium_level"
CONF_MATTER_FAN_HIGH_LEVEL = "matter_fan_high_level"
CONF_USE_MATTER_FAN_LEVELS = "use_matter_fan_levels"
CONF_MATTER_FAN_SPEED_SOURCE = "matter_fan_speed_source"
CONF_MATTER_FAN_CONTROL_MODE = "matter_fan_control_mode"
MATTER_FAN_CONTROL_THREE_LEVELS = "three_levels"
MATTER_FAN_CONTROL_PERCENTAGE = "percentage"
CONF_FAN_MAIN_SOURCE = "fan_main_source"
CONF_FAN_SPEED_SOURCE = "fan_speed_source"
CONF_FAN_PRESET_SOURCE = "fan_preset_source"
CONF_FAN_OSCILLATION_SOURCE = "fan_oscillation_source"
CONF_FAN_DIRECTION_SOURCE = "fan_direction_source"
FAN_ROLE_NONE = "__virtual_layer_no_source__"
FAN_SOURCE_ROLE_FIELDS = {
    "main": CONF_FAN_MAIN_SOURCE,
    "speed": CONF_FAN_SPEED_SOURCE,
    "preset": CONF_FAN_PRESET_SOURCE,
    "oscillation": CONF_FAN_OSCILLATION_SOURCE,
    "direction": CONF_FAN_DIRECTION_SOURCE,
}
CONF_SOURCE_ENTITIES_TEXT = "source_entities_text"
CONF_TEMPLATE_SOURCES_JSON = "template_sources_json"
CONF_TARGET_DEVICE_NAME = "target_device_name"
CONF_POLYGON_GEOJSON_JSON = "polygon_geojson_json"
CONF_POLYGON_FILES_TEXT = "polygon_files_text"
CONF_POLYGON_CATALOG_IDS = "polygon_catalog_ids"
CONF_POLYGON_PERSON = "polygon_person"
CONF_POLYGON_STRATEGY_INPUT = "polygon_strategy"
CONF_POLYGON_DISTANCE_INPUT = "polygon_distance_meters"
CONF_POLYGON_TRACKER_RULES_JSON = "polygon_tracker_rules_json"
CONF_POLYGON_AWAY_STATE_INPUT = "polygon_away_state"
CONF_POLYGON_ESPRESENSE_ANCHORS_JSON = "polygon_espresense_anchors_json"
CONF_DAWARICH_URL_INPUT = "dawarich_url"
CONF_DAWARICH_API_KEY_INPUT = "dawarich_api_key"
CONF_DAWARICH_AUTH_MODE_INPUT = "dawarich_auth_mode"
CONF_DAWARICH_POLL_INTERVAL_INPUT = "dawarich_poll_interval"
CONF_DAWARICH_HISTORY_LIMIT_INPUT = "dawarich_history_limit"
CONF_DAWARICH_PERSON_INPUT = "dawarich_person"
CONF_DAWARICH_SETTINGS = "dawarich_settings"
CONF_DAWARICH_ENABLED_INPUT = "dawarich_enabled"
CONF_DAWARICH_MEMBER_INPUT = "dawarich_member"
CONF_DAWARICH_TEST_INPUT = "dawarich_test_connection"
CONF_DAWARICH_VERIFY_SSL_INPUT = "dawarich_verify_ssl"
CONF_DAWARICH_REQUEST_TIMEOUT_INPUT = "dawarich_request_timeout"
CONF_DAWARICH_INCLUDE_VISITS_INPUT = "dawarich_include_visits"
CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT = "dawarich_visit_lookback_days"
CONF_DAWARICH_MAX_AGE_SECONDS_INPUT = "dawarich_max_age_seconds"
CONF_DAWARICH_MAX_ACCURACY_INPUT = "dawarich_max_accuracy"
CONF_LOCAL_PRESENCE_SETTINGS = "local_presence_settings"
CONF_PRESENCE_ENABLED_INPUT = "presence_enabled"
CAMERA_SOURCE_ENTITY_OPTION = "source_entity"
NEW_DEVICE_TARGET = "__new_device__"
HELPER_UPDATE_AUTO = "automatic"
HELPER_UPDATE_KEEP = "keep_current"
HELPER_UPDATE_FORCE = "force_helper"
# A boiler's climate setpoint is normally water temperature, while the virtual
# climate entity presents a room-temperature setpoint.  This deterministic
# curve maps 32–33°C room requests to about 50.5–52°C water; it deliberately
# has no recovery boost, since a changing output makes the displayed target
# impossible to interpret or reverse reliably.
DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE = (
    "{{ (temperature | float(0)) * 1.5 + 2.5 }}"
)
LEGACY_DIRECT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE = "{{ temperature | float(0) }}"
NUMERIC_OUTLIER_THRESHOLD = 3
SENSOR_AGGREGATION_AVERAGE = "average"
SENSOR_AGGREGATIONS = (
    SENSOR_AGGREGATION_AVERAGE,
    "median",
    "minimum",
    "maximum",
    "sum",
    "first_available",
)
_MISSING_NATIVE_DEFAULT = object()

CLIMATE_NATIVE_TEMPLATE_PROPERTIES = (
    "hvac_modes",
    "hvac_mode",
    "hvac_action",
    "fan_modes",
    "fan_mode",
    "preset_modes",
    "preset_mode",
    "swing_modes",
    "swing_mode",
    "swing_horizontal_modes",
    "swing_horizontal_mode",
    "current_temperature",
    "target_temperature",
    "target_temperature_high",
    "target_temperature_low",
    "min_temp",
    "max_temp",
    "temperature_unit",
    "current_humidity",
    "target_humidity",
    "min_humidity",
    "max_humidity",
    "target_humidity_step",
)
FAN_NATIVE_TEMPLATE_PROPERTIES = (
    "is_on",
    "speed_count",
    "percentage",
    "preset_modes",
    "preset_mode",
    "oscillating",
    "current_direction",
)
HUMIDIFIER_NATIVE_TEMPLATE_PROPERTIES = (
    "is_on",
    "device_class",
    "action",
    "available_modes",
    "mode",
    "current_humidity",
    "target_humidity",
    "min_humidity",
    "max_humidity",
    "target_humidity_step",
)
LEGACY_STATIC_NATIVE_FIELD_ALIASES = {
    "climate": {},
    "fan": {
        FAN_MODE_LIST_FIELD: "preset_modes",
    },
    "humidifier": {
        "class": "device_class",
        HUMIDIFIER_MODE_LIST_FIELD: "available_modes",
    },
}
DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES = {
    "air_quality": {
        # Matter's Air Quality cluster requires an overall categorical value;
        # pollutant concentrations alone leave controllers such as Apple Home
        # displaying the aggregate quality as Unknown.
        "air_quality": "unknown",
    },
    "climate": {
        "hvac_modes": ["off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"],
        "hvac_mode": "off",
        "hvac_action": "off",
        "fan_modes": [],
        "fan_mode": None,
        "preset_modes": [],
        "preset_mode": None,
        "swing_modes": [],
        "swing_mode": None,
        "swing_horizontal_modes": [],
        "swing_horizontal_mode": None,
        "current_temperature": None,
        "target_temperature": 21,
        "target_temperature_high": None,
        "target_temperature_low": None,
        "min_temp": 7,
        "max_temp": 35,
        "target_temperature_step": 1,
        "temperature_unit": "°C",
        "current_humidity": None,
        "target_humidity": None,
        "min_humidity": 30,
        "max_humidity": 99,
        "target_humidity_step": 1,
    },
    "fan": {
        "is_on": False,
        "speed_count": 100,
        "percentage": 0,
        "preset_modes": [],
        "preset_mode": None,
        "oscillating": False,
        "current_direction": "forward",
    },
    "humidifier": {
        "is_on": False,
        "device_class": "humidifier",
        "action": "off",
        "available_modes": [],
        "mode": None,
        "current_humidity": None,
        "target_humidity": 50,
        "min_humidity": 35,
        "max_humidity": 70,
        "target_humidity_step": 5,
    },
}

DOMAIN_NATIVE_SOURCE_TEMPLATE_DEFAULT_VALUES = {
    **DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES,
    "calendar": {"event": None},
    "humidifier": {
        **DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES["humidifier"],
        "action": None,
    },
    "camera": {"frame_interval": 1, "supported_features": 1},
    "climate": {
        **DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES["climate"],
        "hvac_action": None,
        "target_humidity": None,
        "target_temperature": None,
    },
    "fan": {
        **DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES["fan"],
        "speed_count": 0,
        "percentage": None,
        "oscillating": None,
        "current_direction": None,
    },
    "cover": {
        "current_cover_tilt_position": None,
        "is_closed": True,
        "reports_position": True,
        "supported_features": 15,
    },
    "device_tracker": {"location": "not_home", "gps": [0.0, 0.0]},
    "event": {"event_type": "virtual_event"},
    "image": {"content_type": "image/jpeg"},
    "lawn_mower": {"activity": "docked", "supported_features": 7},
    "light": {
        "supported_color_modes": ["onoff"],
        "color_mode": "onoff",
        "hs_color": [0.0, 0.0],
        "xy_color": [0.0, 0.0],
        "rgb_color": [0, 0, 0],
        "rgbw_color": [0, 0, 0, 0],
        "rgbww_color": [0, 0, 0, 0, 0],
        "color_temp_kelvin": 4000,
        "min_color_temp_kelvin": 1000,
        "max_color_temp_kelvin": 40000,
    },
    "lock": {"support_open": True, "is_locked": True},
    "media_player": {
        "media_state": "idle",
        "volume_level": None,
        "media_duration": None,
        "media_position": None,
        "media_track": None,
        "volume_step": 0.05,
        "shuffle": None,
        "repeat": None,
        "supported_features": MATTERBRIDGE_MEDIA_PLAYER_FEATURE_MASK,
    },
    "number": {
        "native_min_value": 0,
        "native_max_value": 100,
        "native_step": 1,
        "native_value": 0,
        "mode": "auto",
    },
    "sensor": {
        "options": None,
        "suggested_display_precision": None,
    },
    "siren": {
        "support_volume": True,
        "support_duration": True,
        "supported_features": 27,
    },
    "text": {
        "native_min": 0,
        "native_max": 255,
        "mode": "text",
        "native_value": "",
    },
    "update": {
        "installed_version": "0.0.0",
        "latest_version": "0.0.0",
        "in_progress": None,
        "update_percentage": None,
        "support_backup": True,
        "supported_features": 9,
    },
    "vacuum": {
        "activity": "docked",
        "battery_level": None,
        "supported_features": 14108,
    },
    "valve": {
        "is_closed": True,
        "reports_position": True,
        "supported_features": 15,
    },
    "water_heater": {
        "operation_list": ["off"],
        "current_operation": "off",
        "min_temp": 35,
        "max_temp": 85,
        "target_temperature_step": 1,
        "temperature_unit": "°C",
        "is_away_mode_on": None,
        "precision": 1,
        "supported_features": 11,
    },
}
DOMAIN_NATIVE_TEMPLATE_PROPERTIES = {
    "ai_task": ("supported_features",),
    "air_quality": (
        "air_quality",
        "particulate_matter_2_5",
        "particulate_matter_10",
        "particulate_matter_0_1",
        "air_quality_index",
        "ozone",
        "carbon_monoxide",
        "carbon_dioxide",
        "sulphur_dioxide",
        "nitrogen_oxide",
        "nitrogen_monoxide",
        "nitrogen_dioxide",
        "unit_of_measurement",
    ),
    "alarm_control_panel": (
        "changed_by",
        "code_arm_required",
        "code_format",
        "supported_features",
    ),
    "assist_satellite": (
        "pipeline_entity_id",
        "vad_sensitivity_entity_id",
        "tts_options",
        "supported_features",
    ),
    "binary_sensor": ("device_class",),
    "button": ("device_class",),
    "calendar": ("event",),
    "camera": (
        "source_entity",
        "image_path",
        "stream_source",
        "entity_picture",
        "frame_interval",
        "is_on",
        "is_recording",
        "is_streaming",
        "motion_detection_enabled",
        "supported_features",
    ),
    "climate": CLIMATE_NATIVE_TEMPLATE_PROPERTIES,
    "conversation": (
        "supported_languages",
        "supports_streaming",
        "supported_features",
    ),
    "cover": (
        "current_cover_position",
        "current_cover_tilt_position",
        "is_opening",
        "is_closing",
        "is_closed",
        "device_class",
        "reports_position",
        "supported_features",
    ),
    "date": ("native_value",),
    "datetime": ("native_value",),
    "device_tracker": (
        "location",
        "gps",
        "latitude",
        "longitude",
        "location_accuracy",
    ),
    "event": ("device_class", "event_types", "event_type", "event_attributes"),
    "fan": FAN_NATIVE_TEMPLATE_PROPERTIES,
    "geolocation": ("latitude", "longitude", "source", "unit_of_measurement"),
    "humidifier": HUMIDIFIER_NATIVE_TEMPLATE_PROPERTIES,
    "image": (
        "source_entity",
        "image_path",
        "image_url",
        "entity_picture",
        "image_last_updated",
        "content_type",
        "svg",
    ),
    "image_processing": ("camera_entity", "confidence", "device_class"),
    "lawn_mower": ("activity", "supported_features"),
    "light": (
        "is_on",
        "supported_color_modes",
        "color_mode",
        "brightness",
        "hs_color",
        "xy_color",
        "color_temp_kelvin",
        "min_color_temp_kelvin",
        "max_color_temp_kelvin",
    ),
    "lock": (
        "support_open",
        "is_locked",
        "is_open",
        "is_locking",
        "is_unlocking",
        "is_jammed",
        "is_opening",
        "changed_by",
        "code_format",
    ),
    "media_player": (
        "media_state",
        "device_class",
        "supported_features",
        "source_list",
        "source",
        "sound_mode_list",
        "sound_mode",
        "volume_level",
        "volume_step",
        "is_volume_muted",
        "media_content_id",
        "media_content_type",
        "media_duration",
        "media_position",
        "media_position_updated_at",
        "media_title",
        "media_artist",
        "media_album_artist",
        "media_album_name",
        "media_series_title",
        "media_season",
        "media_episode",
        "media_channel",
        "media_playlist",
        "media_track",
        "media_image_url",
        "media_image_remotely_accessible",
        "app_id",
        "app_name",
        "group_members",
        "shuffle",
        "repeat",
    ),
    "notify": ("device_class", "supported_features"),
    "number": (
        "native_min_value",
        "native_max_value",
        "native_step",
        "native_value",
        "mode",
        "device_class",
        "native_unit_of_measurement",
    ),
    "remote": ("is_on", "activity_list", "current_activity"),
    "select": ("options", "current_option"),
    "sensor": (
        "device_class",
        "state_class",
        "options",
        "native_unit_of_measurement",
        "suggested_display_precision",
        "suggested_unit_of_measurement",
        "last_reset",
    ),
    "siren": (
        "is_on",
        "available_tones",
        "support_volume",
        "support_duration",
        "supported_features",
    ),
    "stt": (
        "supported_languages",
        "supported_formats",
        "supported_codecs",
        "supported_bit_rates",
        "supported_sample_rates",
        "supported_channels",
    ),
    "switch": ("is_on", "device_class"),
    "text": ("native_min", "native_max", "mode", "pattern", "native_value"),
    "time": ("native_value",),
    "todo": ("todo_items", "supported_features"),
    "tts": (
        "supported_languages",
        "default_language",
        "supported_options",
        "default_options",
    ),
    "update": (
        "installed_version",
        "latest_version",
        "title",
        "auto_update",
        "in_progress",
        "update_percentage",
        "display_precision",
        "device_class",
        "versions",
        "support_backup",
        "release_notes",
        "release_summary",
        "release_url",
        "supported_features",
    ),
    "vacuum": (
        "activity",
        "battery_level",
        "fan_speed_list",
        "fan_speed",
        "supported_features",
    ),
    "valve": (
        "current_valve_position",
        "is_opening",
        "is_closing",
        "is_closed",
        "device_class",
        "reports_position",
        "supported_features",
    ),
    "water_heater": (
        "operation_list",
        "current_operation",
        "min_temp",
        "max_temp",
        "current_temperature",
        "target_temperature",
        "target_temperature_high",
        "target_temperature_low",
        "target_temperature_step",
        "temperature_unit",
        "is_away_mode_on",
        "precision",
        "supported_features",
    ),
    "weather": (
        "condition",
        "native_temperature",
        "native_temperature_unit",
        "native_apparent_temperature",
        "native_dew_point",
        "humidity",
        "native_pressure",
        "native_pressure_unit",
        "native_visibility",
        "native_visibility_unit",
        "native_wind_speed",
        "native_wind_gust_speed",
        "native_wind_speed_unit",
        "wind_bearing",
        "cloud_coverage",
        "ozone",
        "uv_index",
        "native_precipitation_unit",
        "precision",
        "supported_features",
    ),
}

NATIVE_TEMPLATE_ATTRIBUTE_ALIASES = {
    "current_cover_position": "current_position",
    "current_cover_tilt_position": "current_tilt_position",
    "current_direction": "direction",
    "current_valve_position": "current_position",
    "is_away_mode_on": "away_mode",
    "motion_detection_enabled": "motion_detection",
    "native_max": "max",
    "native_max_value": "max",
    "native_min": "min",
    "native_min_value": "min",
    "native_step": "step",
    "native_unit_of_measurement": "unit_of_measurement",
    "target_humidity": "humidity",
    "target_temperature": "temperature",
    "target_temperature_high": "target_temp_high",
    "target_temperature_low": "target_temp_low",
    "target_temperature_step": "target_temp_step",
    "temperature_unit": "unit_of_measurement",
}
NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.update(
    {
        "native_apparent_temperature": "apparent_temperature",
        "native_dew_point": "dew_point",
        "native_precipitation_unit": "precipitation_unit",
        "native_pressure": "pressure",
        "native_pressure_unit": "pressure_unit",
        "native_temperature": "temperature",
        "native_temperature_unit": "temperature_unit",
        "native_visibility": "visibility",
        "native_visibility_unit": "visibility_unit",
        "native_wind_gust_speed": "wind_gust_speed",
        "native_wind_speed": "wind_speed",
        "native_wind_speed_unit": "wind_speed_unit",
    }
)
NATIVE_TEMPLATE_STATE_PROPERTIES = frozenset(
    {
        "activity",
        "air_quality",
        "condition",
        "current_operation",
        "current_option",
        "event_type",
        "hvac_mode",
        "image_last_updated",
        "location",
        "media_state",
        "native_value",
    }
)
NATIVE_TEMPLATE_BOOLEAN_STATE_VALUES = {
    "is_closed": {"closed"},
    "is_closing": {"closing"},
    "is_jammed": {"jammed"},
    "is_locked": {"locked"},
    "is_locking": {"locking"},
    "is_open": {"open"},
    "is_opening": {"opening"},
    "is_recording": {"recording"},
    "is_streaming": {"streaming"},
    "is_unlocking": {"unlocking"},
}
NATIVE_TEMPLATE_MODE_PROPERTIES = frozenset({
    ("climate", "preset_mode"), ("climate", "fan_mode"),
    ("climate", "swing_mode"), ("climate", "swing_horizontal_mode"),
    ("fan", "preset_mode"), ("humidifier", "mode"), ("vacuum", "fan_speed"),
})
NATIVE_TEMPLATE_MODE_LIST_PROPERTIES = frozenset({
    "preset_modes", "fan_modes", "swing_modes", "swing_horizontal_modes",
    "available_modes", "fan_speed_list",
})
NATIVE_TEMPLATE_SUPPORTED_FEATURE_MASKS = {
    ("lock", "support_open"): 1,
    ("siren", "support_volume"): 8,
    ("siren", "support_duration"): 16,
    ("update", "support_backup"): 8,
}
NATIVE_TEMPLATE_BOOLEAN_PROPERTIES = frozenset(
    {
        "auto_update",
        "code_arm_required",
        "in_progress",
        "is_away_mode_on",
        "is_on",
        "is_recording",
        "is_streaming",
        "is_volume_muted",
        "media_image_remotely_accessible",
        "motion_detection_enabled",
        "oscillating",
        "reports_position",
        "shuffle",
        "support_backup",
        "support_duration",
        "support_open",
        "support_volume",
        "supports_streaming",
    }
) | frozenset(NATIVE_TEMPLATE_BOOLEAN_STATE_VALUES)
NATIVE_TEMPLATE_BOOLEAN_ANY_PROPERTIES = frozenset(
    {
        "code_arm_required",
        "reports_position",
        "support_backup",
        "support_duration",
        "support_open",
        "support_volume",
        "supports_streaming",
    }
)
NATIVE_TEMPLATE_LIST_PROPERTIES = frozenset(
    {
        property_name
        for properties in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.values()
        for property_name in properties
        if property_name.endswith(("_list", "_modes", "_languages"))
    }
) | frozenset(
    {
        "activity_list",
        "available_tones",
        "event_types",
        "group_members",
        "options",
        "source_list",
        "supported_color_modes",
        "supported_bit_rates",
        "supported_channels",
        "supported_codecs",
        "supported_formats",
        "supported_sample_rates",
        "todo_items",
        "versions",
    }
)
NATIVE_TEMPLATE_MAPPING_PROPERTIES = frozenset(
    {
        "default_options",
        "event",
        "event_attributes",
        "tts_options",
    }
)
NATIVE_TEMPLATE_ATOMIC_LIST_PROPERTIES = frozenset(
    {
        "gps",
        "hs_color",
        "rgb_color",
        "rgbw_color",
        "rgbww_color",
        "xy_color",
    }
)
NATIVE_TEMPLATE_BITMASK_PROPERTIES = frozenset({"supported_features"})
NATIVE_TEMPLATE_MINIMUM_PROPERTIES = frozenset(
    {
        "min_color_temp_kelvin",
        "min_humidity",
        "min_temp",
        "native_min",
        "native_min_value",
    }
)
NATIVE_TEMPLATE_MAXIMUM_PROPERTIES = frozenset(
    {
        "max_color_temp_kelvin",
        "max_humidity",
        "max_temp",
        "native_max",
        "native_max_value",
    }
)
NATIVE_TEMPLATE_NUMERIC_PROPERTIES = (
    frozenset(
        {
            "air_quality_index",
            "battery_level",
            "brightness",
            "carbon_dioxide",
            "carbon_monoxide",
            "cloud_coverage",
            "confidence",
            "color_temp_kelvin",
            "current_cover_position",
            "current_cover_tilt_position",
            "current_humidity",
            "current_position",
            "current_temperature",
            "current_valve_position",
            "display_precision",
            "frame_interval",
            "humidity",
            "latitude",
            "location_accuracy",
            "longitude",
            "max_humidity",
            "max_temp",
            "min_humidity",
            "min_temp",
            "native_apparent_temperature",
            "native_dew_point",
            "native_max",
            "native_max_value",
            "native_min",
            "native_min_value",
            "native_pressure",
            "native_step",
            "native_temperature",
            "native_visibility",
            "native_wind_gust_speed",
            "native_wind_speed",
            "nitrogen_dioxide",
            "nitrogen_monoxide",
            "nitrogen_oxide",
            "ozone",
            "particulate_matter_0_1",
            "particulate_matter_10",
            "particulate_matter_2_5",
            "percentage",
            "precision",
            "media_duration",
            "media_position",
            "media_track",
            "min_color_temp_kelvin",
            "max_color_temp_kelvin",
            "speed_count",
            "suggested_display_precision",
            "sulphur_dioxide",
            "target_humidity",
            "target_humidity_step",
            "target_temperature",
            "target_temperature_high",
            "target_temperature_low",
            "target_temperature_step",
            "update_percentage",
            "uv_index",
            "volume_level",
            "volume_step",
        }
    )
    | NATIVE_TEMPLATE_MINIMUM_PROPERTIES
    | NATIVE_TEMPLATE_MAXIMUM_PROPERTIES
)
NATIVE_TEMPLATE_DATETIME_PROPERTIES = frozenset(
    {
        "image_last_updated",
        "last_reset",
        "media_position_updated_at",
    }
)


def _native_source_helper_default(platform: str, property_name: str) -> Any:
    """Return a valid fallback used only by generated source helpers."""
    if platform == "air_quality" and property_name != "air_quality":
        return None
    configured = DOMAIN_NATIVE_SOURCE_TEMPLATE_DEFAULT_VALUES.get(platform, {})
    if property_name in configured:
        return copy.deepcopy(configured[property_name])
    if property_name in NATIVE_TEMPLATE_BOOLEAN_PROPERTIES:
        return False
    if property_name in NATIVE_TEMPLATE_BITMASK_PROPERTIES:
        return 0
    if property_name == "gps":
        return [0.0, 0.0]
    if property_name in NATIVE_TEMPLATE_ATOMIC_LIST_PROPERTIES:
        sizes = {
            "hs_color": 2,
            "xy_color": 2,
            "rgb_color": 3,
            "rgbw_color": 4,
            "rgbww_color": 5,
        }
        return [0] * sizes.get(property_name, 0)
    if property_name in NATIVE_TEMPLATE_LIST_PROPERTIES:
        return []
    if property_name in NATIVE_TEMPLATE_MAPPING_PROPERTIES:
        return {}
    if property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES:
        return 0
    return None


def _native_source_snapshot_fallback(
    platform: str,
    property_name: str,
    value: Any,
) -> Any:
    """Return a type-safe literal fallback from a source's current value."""
    if value is None:
        return None
    if property_name in NATIVE_TEMPLATE_BOOLEAN_PROPERTIES:
        try:
            return cv.boolean(value)
        except vol.Invalid:
            return None
    if property_name in NATIVE_TEMPLATE_BITMASK_PROPERTIES:
        if isinstance(value, bool):
            return None
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if value >= 0 else None
    if property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES or (
        platform == "number" and property_name == "native_value"
    ):
        if isinstance(value, bool):
            return None
        try:
            numeric_value = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(numeric_value):
            return None
    if property_name in (
        NATIVE_TEMPLATE_LIST_PROPERTIES | NATIVE_TEMPLATE_ATOMIC_LIST_PROPERTIES
    ) and not isinstance(value, (list, tuple, set, frozenset)):
        return None
    if property_name in NATIVE_TEMPLATE_MAPPING_PROPERTIES and not isinstance(
        value, Mapping
    ):
        return None
    return _json_safe(_plain_options(value))


_AUTO_HELPER_PROFILE_FIELDS = (
    CONF_PLATFORM,
    CONF_INITIAL_VALUE,
    CONF_SOURCE_ENTITIES_TEXT,
    CONF_TEMPLATE_SOURCES_JSON,
    CONF_VALUE_TEMPLATE,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_ICON,
    CONF_ICON_TEMPLATE,
    CONF_EVENT_HOOKS_JSON,
    CONF_ATTRIBUTES_JSON,
    CONF_ATTRIBUTE_SOURCES_JSON,
    CONF_ATTRIBUTE_TEMPLATES_JSON,
    CONF_NATIVE_TEMPLATES_JSON,
    CONF_NATIVE_VALUE_TEMPLATES,
    CONF_COMMAND_ACTIONS_JSON,
    CONF_DOMAIN_OPTIONS_JSON,
    CONF_MOTION_HOLD_MINUTES,
    CONF_MOTION_DETECTION_LOGIC,
    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    *CLIMATE_FORM_FIELDS,
    *FAN_FORM_FIELDS,
    *HUMIDIFIER_FORM_FIELDS,
)

_AUTO_HELPER_JSON_FIELDS = frozenset(
    {
        CONF_TEMPLATE_SOURCES_JSON,
        CONF_EVENT_HOOKS_JSON,
        CONF_ATTRIBUTES_JSON,
        CONF_ATTRIBUTE_SOURCES_JSON,
        CONF_ATTRIBUTE_TEMPLATES_JSON,
        CONF_NATIVE_TEMPLATES_JSON,
        CONF_COMMAND_ACTIONS_JSON,
        CONF_DOMAIN_OPTIONS_JSON,
    }
)

_AUTO_HELPER_TEMPLATE_FIELDS = frozenset(
    {
        CONF_TEMPLATE_SOURCES_JSON,
        CONF_VALUE_TEMPLATE,
        CONF_NATIVE_TEMPLATES_JSON,
    }
)
_AUTO_HELPER_INDEPENDENT_TEMPLATE_FIELDS = frozenset(
    {
        CONF_AVAILABILITY_TEMPLATE,
        CONF_ICON,
        CONF_ICON_TEMPLATE,
        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    }
)

_ATTRIBUTE_HELPER_METADATA_NAMES = (
    frozenset(
        {
            ATTR_FRIENDLY_NAME,
            CONF_ICON,
            CONF_UNIT_OF_MEASUREMENT,
            "attribution",
            "device_class",
            "supported_features",
        }
    )
    | TRANSIENT_SOURCE_ATTRIBUTE_NAMES
)

ACTION_ADD_ENTITY = "add_entity"
ACTION_COPY_ENTITY = "copy_entity"
ACTION_COPY_DEVICE = "copy_device"
CONF_SOURCE_DEVICE = "source_device"
CONF_SOURCE_DEVICE_COPY = "source_device_copy"
ACTION_DELETE_ENTITY = "delete_entity"
ACTION_DELETE_DEVICE = "delete_device"
ACTION_EDIT_ENTITY = "edit_entity"
ACTION_FINISH = "finish"
ACTION_MANAGE_DEVICES = "manage_devices"
ACTION_REGENERATE_ENTITY_IDS = "regenerate_entity_ids"

_COPY_ENTITY_NAME_SUFFIXES = {
    "en": "Copy",
    "ko": "복사본",
}

DEFAULT_ENTITY_DOMAIN = "sensor"
DEFAULT_ENTITY_VALUE = "unknown"
MAX_GENERATED_ENTITY_NAME_LENGTH = 80
MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH = 80
DEFAULT_NUMBER_MIN = 0
DEFAULT_NUMBER_MAX = 100
DEFAULT_INITIAL_VALUES = {
    "climate": "off",
    "fan": "off",
    "humidifier": "off",
}
# A source's current state is useful for building live templates, but is not a
# suitable initial state for a newly created virtual entity.  Until the first
# source/template update arrives, start in a conservative, domain-valid state.
# This deliberately contains no source-derived values.
REFERENCE_INITIAL_VALUES = {
    "alarm_control_panel": "disarmed",
    "binary_sensor": "off",
    "calendar": "off",
    "camera": "off",
    "climate": "off",
    "cover": "closed",
    "device_tracker": "not_home",
    "fan": "off",
    "humidifier": "off",
    "lawn_mower": "idle",
    "light": "off",
    "lock": "locked",
    "media_player": "idle",
    "number": str(DEFAULT_NUMBER_MIN),
    "sensor": "0",
    "siren": "off",
    "switch": "off",
    "vacuum": "docked",
    "valve": "closed",
    "water_heater": "off",
    # State-only domains which have a defined inactive state.
    "conversation": "idle",
    "assist_satellite": "idle",
}
CLIMATE_INITIAL_VALUES = (
    "off",
    "heat",
    "cool",
    "heat_cool",
    "auto",
    "dry",
    "fan_only",
)
CLIMATE_ACTION_VALUES = (
    "off",
    "heating",
    "cooling",
    "drying",
    "fan",
    "idle",
    "preheating",
    "defrosting",
)
TEMPERATURE_UNIT_VALUES = ("°C", "°F", "K")
HUMIDIFIER_ACTION_VALUES = ("off", "humidifying", "drying", "idle")
HUMIDIFIER_CLASS_VALUES = ("humidifier", "dehumidifier")
MATTER_LIGHT_TYPES = ("on_off", "dimmable", "color_temperature", "extended_color")
MATTER_AIR_QUALITY_LEVELS = (
    "source",
    "unknown",
    "good",
    "fair",
    "moderate",
    "poor",
    "very_poor",
    "extremely_poor",
)

# Light colour modes form a control hierarchy for a composite virtual light.
# RGB-capable bulbs can participate in a colour-temperature group, while an
# on/off-only member deliberately reduces the whole group to on/off.
_LIGHT_CAPABILITY_RANK = {
    "on_off": 0,
    "dimmable": 1,
    "color_temperature": 2,
    "extended_color": 3,
}
_LIGHT_CAPABILITY_MODES = {
    "on_off": ["onoff"],
    "dimmable": ["brightness"],
    "color_temperature": ["color_temp"],
    "extended_color": ["hs", "xy", "color_temp"],
}


def _light_source_capability(state) -> str:
    """Classify a source light into its highest usable control profile."""
    raw_modes = state.attributes.get("supported_color_modes", ())
    if isinstance(raw_modes, (list, tuple, set)):
        # Home Assistant's capability declaration is authoritative.  Some
        # bridges leave a stale ``brightness`` attribute on an on/off light;
        # inferring dimming from that value would expose an unsupported Matter
        # level cluster in every newly generated virtual light.
        modes = {str(mode) for mode in raw_modes}
        if modes & {"hs", "xy", "rgb", "rgbw", "rgbww"}:
            return "extended_color"
        if "color_temp" in modes:
            return "color_temperature"
        if "brightness" in modes:
            return "dimmable"
        return "on_off"
    # Older integrations sometimes omit ``supported_color_modes`` entirely.
    # Retain the legacy brightness inference only for those sources.
    if "brightness" in state.attributes:
        return "dimmable"
    return "on_off"


def _lowest_light_capability(states: Collection) -> str:
    """Return the least capable profile represented by selected light sources."""
    if not states:
        return "dimmable"
    return min(
        (_light_source_capability(state) for state in states),
        key=_LIGHT_CAPABILITY_RANK.__getitem__,
    )

_DOMAIN_OPTION_RESERVED_KEYS = {
    *bc.FLOOR_DEFAULTS,
    *sc.OPTION_KEYS,
    CONF_MATTERBRIDGE_CONTROL_LABEL,
    CONF_MATTERBRIDGE_CONTROLS_ENABLED,
    bc.ENABLED,
    bc.FORMULA,
    CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID,
    CONF_AIR_QUALITY_LOGIC,
    ATTR_ENTITY_ID,
    ATTR_ENTITY_KEY,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIQUE_ID,
    CONF_PLATFORM,
    CONF_NAME,
    CONF_INITIAL_VALUE,
    CONF_INITIAL_AVAILABILITY,
    CONF_PERSISTENT,
    CONF_SOURCE_ENTITIES,
    CONF_TEMPLATE_SOURCES,
    CONF_PULL_INTERVAL,
    CONF_DIAGNOSTIC_INTERVAL,
    CONF_DIAGNOSTIC_DETAILS,
    CONF_DIAGNOSTIC_DETAILS_UNTIL,
    CONF_ATTRIBUTE_CLEANUP_INTERVAL,
    CONF_DIAGNOSTIC_ATTRIBUTES,
    CONF_DEBUG_TARGET,
    CONF_VALUE_TEMPLATE,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_ATTRIBUTES,
    CONF_ICON,
    CONF_ICON_TEMPLATE,
    CONF_AUTO_HELPER,
    CONF_ATTRIBUTE_SOURCES,
    CONF_ATTRIBUTE_TEMPLATES,
    CONF_NATIVE_TEMPLATES,
    CONF_COMMAND_ACTIONS,
    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    CONF_EVENT_HOOKS,
    CONF_POLYGONAL_ZONE,
    CONF_DAWARICH,
    CONF_LOCAL_PRESENCE,
    CONF_PRESENCE_CLASSIFICATION,
    ATTR_DEVICE_ID,
    CONF_MANUFACTURER,
    CONF_MODEL,
    CONF_SW_VERSION,
    CONF_HW_VERSION,
    CONF_SERIAL_NUMBER,
    CONF_CONFIGURATION_URL,
    CONF_SUGGESTED_AREA,
    CONF_VIA_DEVICE_ID,
}

MULTILINE_TEXT_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiline=True),
)


class _JinjaLogicSelector(selector.TemplateSelector):
    """Template selector that can also round-trip legacy structured defaults."""

    def __call__(self, data: Any) -> Any:
        if isinstance(data, (dict, list)):
            return data
        # Defer compilation to the config-flow validator so errors can be
        # attached to the correct advanced field (and legacy JSON text can be
        # migrated by the existing parser).
        if isinstance(data, str):
            return data
        return super().__call__(data)


# Templates use the Home Assistant template editor. Structured advanced values
# are YAML text, not individual Jinja templates. Assigning TemplateSelector to
# dict/list defaults renders their descriptions but no usable editor in current
# Home Assistant frontends.
TEMPLATE_SELECTOR = _JinjaLogicSelector()
YAML_TEXT_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiline=True),
)
ICON_SELECTOR = selector.IconSelector(selector.IconSelectorConfig())
ENTITY_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        multiple=True,
        reorder=True,
    ),
)
PULL_INTERVAL_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0,
        step=1,
        mode=selector.NumberSelectorMode.BOX,
    ),
)
POLYGON_DISTANCE_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1,
        step="any",
        mode=selector.NumberSelectorMode.BOX,
    ),
)


def _native_property_selector(platform: str, property_name: str):
    """Return a useful editor while keeping native values template-backed."""
    return TEMPLATE_SELECTOR


def _media_player_source_priority_schema(
    source_entities: Collection[str], defaults: Mapping | None = None
) -> vol.Schema:
    """Choose ordered source fallbacks for each media-player property."""
    defaults = defaults or {}
    sources = list(source_entities)
    schema = {}
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES["media_player"]:
        selected = defaults.get(property_name, [])
        selected = [item for item in selected if item in sources]
        schema[vol.Optional(property_name, default=selected)] = selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="media_player",
                include_entities=sources,
                multiple=True,
                reorder=True,
            )
        )
    return _complete_form_schema(vol.Schema(schema))


def _media_player_common_priority(defaults: Mapping) -> list[str]:
    """Return the shared configured order, or no order for mixed overrides."""
    priorities = _mapping_or_empty(defaults.get(CONF_MEDIA_PLAYER_SOURCE_PRIORITIES))
    orders = [tuple(value) for value in priorities.values() if isinstance(value, list)]
    return list(orders[0]) if orders and all(order == orders[0] for order in orders) else []


def _media_player_priority_template(property_name: str, entity_ids: list[str]) -> str:
    """Use an active player first, then ordered sources with usable values."""
    attribute_name = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(
        property_name, property_name
    )
    is_state = property_name in {"media_state", *NATIVE_TEMPLATE_STATE_PROPERTIES}
    candidate = "states(entity_id)" if is_state else f"state_attr(entity_id, {attribute_name!r})"
    if is_state:
        candidate = (
            "(states(entity_id) if states(entity_id) in "
            "['on', 'off', 'idle', 'playing', 'paused', 'buffering', 'standby'] else none)"
        )
    inactive_values = "['unknown', 'unavailable', '']"
    fallback = repr(_plain_options(_native_source_helper_default("media_player", property_name)))
    # Apple TV often remains ``on`` while a TV input is being watched.  Only
    # a player with an actual playback session wins the first pass; a second
    # pass still makes every configured source a safe fallback.
    return (
        "{% set ns = namespace(value=none) %}"
        f"{{% for entity_id in {entity_ids!r} %}}"
        f"{{% set candidate = {candidate} %}}"
        "{% if ns.value is none and states(entity_id) in ['playing', 'paused', 'buffering'] "
        "and candidate is not none and candidate not in ['unknown', 'unavailable', ''] %}"
        "{% set ns.value = candidate %}{% endif %}{% endfor %}"
        f"{{% for entity_id in {entity_ids!r} %}}"
        f"{{% set candidate = {candidate} %}}"
        "{% if ns.value is none and states(entity_id) not in "
        + ("['unknown', 'unavailable']" if is_state else "['off', 'idle', 'unknown', 'unavailable']")
        + " and candidate is not none "
        f"and candidate not in {inactive_values} %}}"
        "{% set ns.value = candidate %}{% endif %}{% endfor %}"
        f"{{{{ ns.value if ns.value is not none else {fallback} }}}}"
    )


def _apply_media_player_source_priorities(
    defaults: Mapping,
    priorities: Mapping[str, Any],
    source_entities: Collection[str],
) -> dict[str, Any]:
    """Persist explicit media property priorities and their generated helpers."""
    result = dict(defaults)
    allowed = set(source_entities)
    normalized = {}
    templates = dict(_native_template_mapping(result.get(CONF_NATIVE_VALUE_TEMPLATES)))
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES["media_player"]:
        values = priorities.get(property_name, [])
        if not isinstance(values, list):
            continue
        values = [item for item in values if isinstance(item, str) and item in allowed]
        if values:
            normalized[property_name] = values
            templates[property_name] = _media_player_priority_template(property_name, values)
        elif "states(entity_id) in ['playing', 'paused', 'buffering']" in templates.get(
            property_name, ""
        ):
            # This is one of our generated helpers, not a hand-written
            # template. Reset it to the normal configured source order when
            # the user clears the property-specific override.
            templates[property_name] = _media_player_priority_template(
                property_name, list(source_entities)
            )
    result[CONF_MEDIA_PLAYER_SOURCE_PRIORITIES] = normalized
    result[CONF_NATIVE_VALUE_TEMPLATES] = templates
    return result


def _form_suggestion(value: Any) -> Any:
    """Keep frontend values identical to defaults, including empty values.

    Home Assistant uses suggested_value as editable input, not a placeholder.
    Injecting examples here adds fake sources and actions to empty entities;
    structured examples also fail validation in the YAML text selectors before
    the flow handler runs.
    """
    return _plain_options(value)


def _editable_optional(field_name: str, value: Any) -> vol.Optional:
    """Expose generated logic as both a suggestion and the editable value."""
    return vol.Optional(
        field_name,
        default=value,
        description={"suggested_value": _form_suggestion(value)},
    )


def _complete_form_schema(schema: vol.Schema) -> vol.Schema:
    """Populate actual defaults and matching suggestions throughout a form."""
    for marker, validator in schema.schema.items():
        if not isinstance(marker, vol.Marker):
            continue

        nested_schema = (
            validator
            if isinstance(validator, vol.Schema)
            else validator.schema
            if isinstance(validator, section)
            else None
        )
        if nested_schema is not None:
            _complete_form_schema(nested_schema)
            try:
                section_value = nested_schema({})
            except vol.Invalid:
                section_value = None
            if section_value:
                marker.default = vol.default_factory(_plain_options(section_value))

        if marker.default is vol.UNDEFINED:
            default = vol.UNDEFINED
            if isinstance(validator, selector.SelectSelector):
                if validator.config.get("multiple"):
                    default = []
                else:
                    options = validator.config.get("options", [])
                    if options:
                        first = options[0]
                        default = (
                            first.get("value") if isinstance(first, Mapping) else first
                        )
            elif isinstance(
                validator, selector.EntitySelector
            ) and validator.config.get("multiple"):
                default = []
            if default is not vol.UNDEFINED:
                marker.default = vol.default_factory(_plain_options(default))

        if marker.default is not vol.UNDEFINED:
            try:
                value = marker.default()
            except (RecursionError, TypeError, ValueError):
                continue
            description = dict(marker.description or {})
            description["suggested_value"] = _form_suggestion(value)
            marker.description = description
        else:
            # Optional selectors such as a single person entity cannot validate
            # an empty value. They still receive an explicit blank suggestion.
            description = dict(marker.description or {})
            description["suggested_value"] = ""
            marker.description = description
    return schema


def _reference_entity_schema(
    entity_ids: list[str] | None = None,
    device_options: list[dict[str, str]] | None = None,
    default_device_name: str | None = None,
    creation: bool = False,
    creation_kind: str = "standard",
) -> vol.Schema:
    """Build the copy-source selector with the entity's current sources."""
    schema = {
        vol.Optional(
            CONF_REFERENCE_ENTITY_ID,
            default=entity_ids or [],
        ): ENTITY_SELECTOR,
    }
    if creation:
        schema[vol.Optional("tracker_creation", default=creation_kind if creation_kind in ("standard", "dawarich", "wifi", "ble") else "standard")] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=["standard", "dawarich", "wifi", "ble"],
                translation_key="tracker_creation",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
    if device_options:
        valid_device_names = {option["value"] for option in device_options}
        default_device_name = (
            default_device_name
            if default_device_name in valid_device_names
            else NEW_DEVICE_TARGET
        )
        schema[
            vol.Optional(
                CONF_TARGET_DEVICE_NAME,
                default=default_device_name,
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=device_options,
                translation_key="target_device",
                mode=selector.SelectSelectorMode.DROPDOWN,
            ),
        )
    return _complete_form_schema(vol.Schema(schema))


def _tracker_creation_defaults(user_input):
    """Start a managed tracker without requiring an existing tracker entity."""
    kind = user_input.get("tracker_creation", "standard")
    if kind == "standard":
        return None
    if kind not in {"dawarich", "wifi", "ble"}:
        raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID)
    sources = _normalize_reference_entity_ids(user_input.get(CONF_REFERENCE_ENTITY_ID))
    if any(source.split(".", 1)[0] not in (
        {"device_tracker", "binary_sensor", "sensor"} if kind == "wifi" else {"device_tracker"}
    ) for source in sources):
        raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID)
    defaults = {
        CONF_PLATFORM: "device_tracker",
        CONF_ENTITY_NAME: {"dawarich": "Dawarich", "wifi": "Wi-Fi Presence", "ble": "BLE Presence"}[kind],
        CONF_SOURCE_ENTITIES_TEXT: "\n".join(sources) if kind != "wifi" else "",
    }
    if kind == "dawarich":
        defaults[CONF_DAWARICH_ENABLED_INPUT] = True
    else:
        defaults[CONF_PRESENCE_ENABLED_INPUT] = True
        defaults["presence_wifi_entities"] = sources if kind == "wifi" else []
    return _complete_domain_form_defaults(defaults)


def _helper_update_schema(
    calibration_template: str | None = None,
    boiler_defaults: Mapping[str, Any] | None = None,
) -> vol.Schema:
    """Choose how generated templates are handled after source changes."""
    schema = {
        vol.Required(
            CONF_HELPER_UPDATE_MODE,
            default=HELPER_UPDATE_AUTO,
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    HELPER_UPDATE_AUTO,
                    HELPER_UPDATE_KEEP,
                    HELPER_UPDATE_FORCE,
                ],
                translation_key="helper_update_mode",
                mode=selector.SelectSelectorMode.LIST,
            )
        ),
    }
    if calibration_template is not None:
        schema[
            _editable_optional(
                CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
                calibration_template,
            )
        ] = TEMPLATE_SELECTOR
        schema.update(_boiler_feedback_schema(boiler_defaults))
    return _complete_form_schema(vol.Schema(schema))


def _boiler_feedback_schema(defaults: Mapping[str, Any] | None = None) -> dict:
    """Expose feedback alongside its base calibration in every helper step."""
    defaults = defaults or {}
    return {
        **_floor_feedback_schema(defaults),
        vol.Optional(
            bc.CALIBRATION_ENABLED,
            default=defaults.get(bc.CALIBRATION_ENABLED, True),
        ): selector.BooleanSelector(),
        vol.Optional(
            bc.ENABLED, default=defaults.get(bc.ENABLED, False)
        ): selector.BooleanSelector(),
        _editable_optional(
            bc.FORMULA, defaults.get(bc.FORMULA, bc.DEFAULT_FORMULA)
        ): TEMPLATE_SELECTOR,
    }


def _setpoint_compensation_schema(defaults) -> dict:
    """Room-sensor setpoint compensation for air conditioners/heat pumps."""
    schema = {
        vol.Optional(sc.ENABLED, default=defaults.get(sc.ENABLED, False)):
            selector.BooleanSelector(),
    }
    steps = {
        "compensation_max_offset": 0.5,
        "compensation_deadband": 0.1,
        "compensation_integral_gain": 0.1,
        "compensation_min_interval_minutes": 1,
    }
    for key, (low, high) in sc.BOUNDS.items():
        schema[vol.Optional(key, default=defaults.get(key, sc.DEFAULTS[key]))] = (
            selector.NumberSelector(selector.NumberSelectorConfig(
                min=low, max=high, step=steps[key],
                mode=selector.NumberSelectorMode.BOX,
            ))
        )
    return schema


def _floor_feedback_schema(defaults):
    schema = {}
    for key, default in bc.FLOOR_DEFAULTS.items():
        marker = vol.Optional(key, default=defaults.get(key, default))
        if key in bc.FLOOR_BOUNDS:
            low, high = bc.FLOOR_BOUNDS[key]
            control = selector.NumberSelector(selector.NumberSelectorConfig(min=low, max=high, step=0.1, mode=selector.NumberSelectorMode.BOX))
        elif isinstance(default, bool):
            control = selector.BooleanSelector()
        elif key == "room_aggregation":
            control = selector.SelectSelector(selector.SelectSelectorConfig(
                options=["average", "coldest", "weighted"],
                translation_key="boiler_room_aggregation",
                mode=selector.SelectSelectorMode.DROPDOWN,
            ))
        elif key == "outdoor_temperature_entity_id":
            # Sources use entity pickers, not free text (empty means unused).
            marker = vol.Optional(key, description={
                "suggested_value": defaults.get(key) or None,
            })
            control = selector.EntitySelector(selector.EntitySelectorConfig(
                domain=["sensor", "weather"],
            ))
        elif key == "room_weights":
            control = selector.ObjectSelector()
        else:
            control = selector.TextSelector()
        schema[marker] = control
    return schema


def _boiler_temperature_calibration_schema(default: bool = False) -> vol.Schema:
    """Ask before generating boiler helpers that transform setpoints.

    A boiler integration may already accept a room-temperature setpoint.  In
    that case generating the historical room-to-water conversion would change
    the requested temperature unexpectedly, so the safe new-entity default is
    direct pass-through.
    """
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    bc.CALIBRATION_ENABLED,
                    default=default,
                ): selector.BooleanSelector(),
            }
        )
    )


def _submitted_boiler_feedback(user_input: Mapping[str, Any]) -> dict:
    """Only explicit feedback edits override existing values/helper policies."""
    return {
        key: user_input[key]
        for key in (bc.CALIBRATION_ENABLED, bc.ENABLED, bc.FORMULA, *bc.FLOOR_DEFAULTS)
        if key in user_input
    }


def _boiler_calibration_form_default(value: Any) -> Any:
    """Offer the base room-to-water curve for an untouched legacy default.

    A different value is an explicit user calibration and must remain intact.
    """
    if (
        isinstance(value, str)
        and value.strip() == LEGACY_DIRECT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
    ):
        return DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
    return value


def _boiler_target_temperature_template(
    climate_entity_id: str,
    calibration_template: str,
) -> str:
    """Convert a reported boiler-water target back to a room target.

    The calibration formula is deliberately one-way (room request -> boiler
    setpoint).  Search the virtual climate's normal 22–40°C range at its 0.1°C
    resolution for the closest resulting boiler value.  This keeps a request
    such as 27°C -> 52°C displayed as 27°C after the boiler reports 52°C,
    without requiring users to maintain a second, inverse formula.
    """
    return (
        "{% set boiler_target = state_attr(" + repr(climate_entity_id)
        + ", 'temperature') | float(none) %}"
        "{% set ns = namespace(value=none, distance=none) %}"
        "{% for step in range(220, 401) %}"
        "{% set temperature = step / 10 %}"
        "{% set command_data = {'temperature': temperature} %}"
        "{% set entity_id = this.entity_id if this is not none else '' %}"
        "{% set calibrated %}" + calibration_template + "{% endset %}"
        "{% set candidate = calibrated | float(none) %}"
        "{% if boiler_target is not none and candidate is not none %}"
        "{% set distance = (candidate - boiler_target) | abs %}"
        "{% if ns.distance is none or distance < ns.distance %}"
        "{% set ns.value = temperature %}{% set ns.distance = distance %}"
        "{% endif %}{% endif %}{% endfor %}"
        "{{ ns.value if ns.value is not none else none }}"
    )


def _helper_usage_schema(
    calibration_template: str | None = None,
    boiler_defaults: Mapping[str, Any] | None = None,
) -> vol.Schema:
    """Choose helper usage and, for a boiler, its room-to-water formula."""
    schema = {
        vol.Required(
            CONF_USE_TEMPLATE_HELPER,
            default=True,
        ): selector.BooleanSelector(),
    }
    if calibration_template is not None:
        schema[
            _editable_optional(
                CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
                calibration_template,
            )
        ] = TEMPLATE_SELECTOR
        schema.update(_boiler_feedback_schema(boiler_defaults))
    return _complete_form_schema(vol.Schema(schema))


def _matter_fan_level_schema(levels: tuple[int, ...]) -> vol.Schema:
    """Select the source steps represented by Matter's three fan speeds."""
    defaults = (levels[0], levels[len(levels) // 2], levels[-1])
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(CONF_USE_MATTER_FAN_LEVELS, default=True): cv.boolean,
                vol.Required(CONF_MATTER_FAN_LOW_LEVEL, default=defaults[0]): vol.In(
                    levels
                ),
                vol.Required(CONF_MATTER_FAN_MEDIUM_LEVEL, default=defaults[1]): vol.In(
                    levels
                ),
                vol.Required(CONF_MATTER_FAN_HIGH_LEVEL, default=defaults[2]): vol.In(
                    levels
                ),
            }
        )
    )


def _matter_fan_source_schema(source_ids: Collection[str]) -> vol.Schema:
    """Choose which combined fan source owns the physical speed control."""
    choices = tuple(source_ids)
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(CONF_MATTER_FAN_SPEED_SOURCE, default=choices[0]): vol.In(
                    choices
                ),
            }
        )
    )


def _matter_fan_control_mode_schema() -> vol.Schema:
    """Choose a compatibility profile for a stepped fan source."""
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_MATTER_FAN_CONTROL_MODE,
                    default=MATTER_FAN_CONTROL_PERCENTAGE,
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            MATTER_FAN_CONTROL_PERCENTAGE,
                            MATTER_FAN_CONTROL_THREE_LEVELS,
                        ],
                        translation_key="matter_fan_control_mode",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
    )


def _fan_source_role_schema(
    choices: Mapping[str, Collection[str]], defaults: Mapping[str, str] | None = None
) -> vol.Schema:
    """Choose the source entity responsible for each combined fan role."""
    defaults = defaults or {}
    schema = {}
    for role, field in FAN_SOURCE_ROLE_FIELDS.items():
        options = tuple(choices.get(role, ()))
        if role == "main":
            default = defaults.get(role)
            schema[
                vol.Required(
                    field, default=default if default in options else options[0]
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(options),
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        elif options:
            default = defaults.get(role)
            schema[
                vol.Required(
                    field, default=default if default in options else options[0]
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[FAN_ROLE_NONE, *options],
                    translation_key="fan_source_role",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
    return _complete_form_schema(vol.Schema(schema))


_SINGLE_SOURCE_TARGET_DOMAINS = {
    "input_text": ("text",),
    "image": ("image", "camera"),
    "climate": ("climate",),
    "fan": ("fan", "switch", "light"),
    "humidifier": ("humidifier", "switch", "fan"),
    "input_boolean": ("binary_sensor", "switch", "fan", "light"),
    "light": ("light", "switch", "fan"),
    "switch": ("switch", "fan", "light"),
}


def _source_target_domains(
    source_entity_ids: str | Collection[str],
    inferred_platform: str,
    preserved_platform: str | None = None,
) -> tuple[str, ...]:
    """Return supported target domains for the selected source composition."""
    entity_ids = (
        [source_entity_ids]
        if isinstance(source_entity_ids, str)
        else list(source_entity_ids)
    )
    configured: tuple[str, ...] = ()
    if len(entity_ids) == 1:
        source_domain = entity_ids[0].split(".", 1)[0]
        configured = _SINGLE_SOURCE_TARGET_DOMAINS.get(source_domain, ())
    if _sensor_conversion_choices(entity_ids):
        configured = (*configured, "sensor")
    if entity_ids and all(
        entity_id.split('.', 1)[0] in {"sensor", "number", "air_quality"}
        for entity_id in entity_ids
    ):
        configured = (*configured, "air_quality")
    if _binary_sensor_conversion_choices(entity_ids):
        configured = (*configured, "binary_sensor")
    elif _humidifier_component_profile(entity_ids) is not None:
        configured = ("humidifier",)
    elif any(
        entity_id.split(".", 1)[0] in LOCATION_SOURCE_DOMAINS
        for entity_id in entity_ids
    ) and any(
        entity_id.split(".", 1)[0] in BOOLEAN_SOURCE_DOMAINS for entity_id in entity_ids
    ):
        # GPS/iCloud trackers and local presence (Wi-Fi, ESPresense, BLE) are
        # intentionally composable into one tracker.
        configured = ("device_tracker",)
    preserved = (
        (preserved_platform,) if preserved_platform in VIRTUAL_ENTITY_DOMAINS else ()
    )
    return tuple(dict.fromkeys((inferred_platform, *configured, *preserved)))


def _entity_type_schema(
    source_entity_ids: str | Collection[str],
    inferred_platform: str,
    default_platform: str | None = None,
) -> vol.Schema:
    """Choose a compatible target domain for one or more source entities."""
    platforms = _source_target_domains(
        source_entity_ids,
        inferred_platform,
        default_platform,
    )
    selected = default_platform if default_platform in platforms else inferred_platform
    options = [
        {"value": platform, "label": platform.replace("_", " ").title()}
        for platform in platforms
    ]
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(CONF_TARGET_ENTITY_TYPE, default=selected): (
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            translation_key="entity_type",
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                ),
            }
        )
    )


def _has_entity_type_choice(
    source_entity_ids: Collection[str],
    inferred_platform: str,
    preserved_platform: str | None = None,
) -> bool:
    """Return whether the selected sources support more than one target type."""
    return (
        len(
            _source_target_domains(
                source_entity_ids,
                inferred_platform,
                preserved_platform,
            )
        )
        > 1
    )


# Properties exposed by native domains that have a well-defined sensor
# representation. The value is (source attribute, sensor device class, unit
# attribute on the source, fallback unit, conversion). Keep this semantically
# typed: copying arbitrary attributes to a sensor would create invalid
# device-class/unit combinations and break long-term statistics.
_SENSOR_CONVERSION_PROPERTIES = {
    "air_quality": (
        ("particulate_matter_0_1", None, "unit_of_measurement", "μg/m³", "direct"),
        ("particulate_matter_2_5", "pm25", "unit_of_measurement", "μg/m³", "direct"),
        ("particulate_matter_10", "pm10", "unit_of_measurement", "μg/m³", "direct"),
        ("air_quality_index", "aqi", None, "", "direct"),
        ("ozone", "ozone", "unit_of_measurement", "μg/m³", "direct"),
        ("carbon_monoxide", "carbon_monoxide", "unit_of_measurement", "ppm", "direct"),
        # Legacy air_quality exposes one mass-concentration unit for every gas,
        # while Home Assistant's carbon_dioxide sensor class accepts only ppm.
        # Preserve the truthful unit without attaching an incompatible class;
        # native sensor-domain CO2 sources retain their carbon_dioxide class.
        ("carbon_dioxide", None, "unit_of_measurement", "ppm", "direct"),
        (
            "sulphur_dioxide",
            "sulphur_dioxide",
            "unit_of_measurement",
            "μg/m³",
            "direct",
        ),
        (
            "nitrogen_monoxide",
            "nitrogen_monoxide",
            "unit_of_measurement",
            "μg/m³",
            "direct",
        ),
        ("nitrogen_oxide", None, "unit_of_measurement", "μg/m³", "direct"),
        (
            "nitrogen_dioxide",
            "nitrogen_dioxide",
            "unit_of_measurement",
            "μg/m³",
            "direct",
        ),
    ),
    "climate": (
        ("current_temperature", "temperature", "temperature_unit", "°C", "direct"),
        ("temperature", "temperature", "temperature_unit", "°C", "direct"),
        ("target_temp_high", "temperature", "temperature_unit", "°C", "direct"),
        ("target_temp_low", "temperature", "temperature_unit", "°C", "direct"),
        ("current_humidity", "humidity", None, "%", "percent_clamped"),
        ("humidity", "humidity", None, "%", "percent_clamped"),
    ),
    "humidifier": (
        ("current_humidity", "humidity", None, "%", "percent_clamped"),
        ("humidity", "humidity", None, "%", "percent_clamped"),
    ),
    "water_heater": (
        ("current_temperature", "temperature", "temperature_unit", "°C", "direct"),
        ("temperature", "temperature", "temperature_unit", "°C", "direct"),
    ),
    "weather": (
        ("temperature", "temperature", "temperature_unit", "°C", "direct"),
        ("humidity", "humidity", None, "%", "percent_clamped"),
        ("pressure", "pressure", "pressure_unit", "hPa", "direct"),
        ("wind_speed", "wind_speed", "wind_speed_unit", "m/s", "direct"),
        ("visibility", "distance", "visibility_unit", "km", "direct"),
        ("precipitation", "precipitation", "precipitation_unit", "mm", "direct"),
    ),
    "cover": (
        ("current_position", None, None, "%", "percent_clamped"),
        ("current_tilt_position", None, None, "%", "percent_clamped"),
    ),
    "valve": (("current_position", None, None, "%", "percent_clamped"),),
    "vacuum": (("battery_level", "battery", None, "%", "percent_clamped"),),
    "fan": (("percentage", None, None, "%", "percent_clamped"),),
    "light": (("brightness", None, None, "%", "brightness_percent"),),
    "media_player": (("volume_level", None, None, "%", "fraction_percent"),),
    # Number is state-backed, unlike the native-property conversions above.
    # Preserve its unit and device class where Home Assistant provides them.
    "number": (("state", None, "unit_of_measurement", "", "direct"),),
    "sensor": (("state", None, "unit_of_measurement", "", "direct"),),
}

_SENSOR_UNIT_CONVERSIONS = (
    (
        "μg/m³",
        {"μg/m³": 1.0, "mg/m³": 1000.0},
    ),
    ("ppm", {"ppm": 1.0, "ppb": 0.001}),
    ("Bq/m³", {"Bq/m³": 1.0, "pCi/L": 37.0}),
)


def _sensor_unit_conversion_profile(
    units: Collection[str | None],
) -> tuple[str, tuple[float, ...]] | None:
    """Return a canonical compatible unit and per-source scale factors."""
    normalized = tuple(aq_options.normalize_unit(unit) if isinstance(unit, str) else "" for unit in units)
    for canonical, factors in _SENSOR_UNIT_CONVERSIONS:
        if all(unit in factors for unit in normalized):
            return canonical, tuple(factors[unit] for unit in normalized)
    if len(set(normalized)) == 1:
        return normalized[0], tuple(1.0 for _unit in normalized)
    return None


def _sensor_unit_conversion_transforms(
    units: Collection[str | None], device_class: str | None = None
) -> tuple[str, tuple[tuple[float, float], ...]] | None:
    """Return a canonical unit and affine transforms for sensor values.

    The legacy profiles cover particulate and gas aliases which Home Assistant
    deliberately does not expose through a generic converter.  For every
    standard sensor device class, defer to Home Assistant's own converter so
    the flow supports temperature offsets (°F ↔ °C), as well as power, energy,
    distance, pressure, and other conversion families.
    """
    if device_class in aq_options.VOC_QUANTITIES:
        normalized_voc = tuple(aq_options.normalize_unit(unit) for unit in units)
        if normalized_voc and all(unit in aq_options.VOC_MG_FACTORS for unit in normalized_voc):
            return "mg/m³", tuple((aq_options.VOC_MG_FACTORS[unit], 0.0) for unit in normalized_voc)
        return None
    if profile := _sensor_unit_conversion_profile(units):
        unit, factors = profile
        return unit, tuple((factor, 0.0) for factor in factors)

    normalized = tuple(aq_options.normalize_unit(unit) for unit in units)
    converter = SENSOR_UNIT_CONVERTERS.get(device_class)
    if (
        not converter
        or not normalized
        or any(unit not in converter.VALID_UNITS for unit in normalized)
    ):
        return None

    canonical = normalized[0]
    try:
        transforms = tuple(
            (
                converter.convert(1.0, unit, canonical)
                - converter.convert(0.0, unit, canonical),
                converter.convert(0.0, unit, canonical),
            )
            for unit in normalized
        )
    except (TypeError, ValueError):
        return None
    return canonical, transforms


def _sensor_state_sources_support_numeric_conversion(entity_ids, hass) -> bool:
    """Return whether sensor states are numeric or typed temporary unknowns."""
    for entity_id in entity_ids:
        if entity_id.split(".", 1)[0] != "sensor":
            return False
        state = hass.states.get(entity_id)
        if state is None:
            return False
        if _convert_sensor_numeric_value(state.state, "direct") is not None:
            continue
        if state.state not in {"unknown", "unavailable"}:
            return False
        if not (
            state.attributes.get("device_class")
            or state.attributes.get("unit_of_measurement")
        ):
            return False
    return True


def _typed_measurement_properties(
    entity_id: str, hass=None
) -> dict[str, tuple[str, str | None, str, str]] | None:
    """Describe typed, numeric measurements one source can contribute.

    ``None`` means a state-backed source whose device class is not available
    yet.  The caller may still expose a native-domain conversion choice, then
    validates it once Home Assistant has supplied the source metadata.
    """
    domain = entity_id.split(".", 1)[0]
    if domain in {"sensor", "number"}:
        if hass is None:
            return None
        state = hass.states.get(entity_id)
        device_class = aq_options.canonical_quantity(state.attributes.get("device_class")) if state else None
        if state is not None and aq_options.infer_quantity(state) in aq_options.VOC_QUANTITIES:
            device_class = aq_options.VOC_QUANTITIES[0]
        if not isinstance(device_class, str) or not device_class:
            return {}
        return {device_class: ("state", "unit_of_measurement", "", "direct")}

    properties = {}
    for (
        attribute,
        device_class,
        unit_attribute,
        fallback_unit,
        conversion,
    ) in _SENSOR_CONVERSION_PROPERTIES.get(domain, ()):
        if device_class:
            # Catalog order defines the canonical property. A climate's
            # current temperature is a measurement; its setpoint is not.
            properties.setdefault(
                device_class,
                (attribute, unit_attribute, fallback_unit, conversion),
            )
    return properties


def _sensor_source_conversion_choices(
    entity_id: str, hass=None
) -> dict[str, tuple[str, str | None, str | None, str, str]]:
    """Return every safe measurement an individual source can contribute."""
    domain = entity_id.split(".", 1)[0]
    if domain in {"sensor", "number"}:
        state = hass.states.get(entity_id) if hass is not None else None
        device_class = aq_options.canonical_quantity(state.attributes.get("device_class")) if state else None
        if state is not None and aq_options.infer_quantity(state) in aq_options.VOC_QUANTITIES:
            device_class = aq_options.VOC_QUANTITIES[0]
        if device_class is not None and not isinstance(device_class, str):
            return {}
        return {"state": ("state", device_class, "unit_of_measurement", "", "direct")}
    return {
        attribute: (attribute, device_class, unit_attribute, fallback_unit, conversion)
        for attribute, device_class, unit_attribute, fallback_unit, conversion in _SENSOR_CONVERSION_PROPERTIES.get(
            domain, ()
        )
    }


def _sensor_source_conversion_field(index: int) -> str:
    """Return the stable form field for one selected source position."""
    return f"{CONF_SENSOR_SOURCE_CONVERSION_PREFIX}{index}"


def _sensor_conversion_choice_from_source_selections(
    entity_ids: tuple[str, ...], hass, user_input: Mapping[str, Any]
):
    """Validate per-source selections and build one generated helper profile."""
    descriptors = []
    for index, entity_id in enumerate(entity_ids):
        source_choices = _sensor_source_conversion_choices(entity_id, hass)
        descriptor = source_choices.get(user_input.get(_sensor_source_conversion_field(index)))
        if descriptor is None:
            return None
        descriptors.append(descriptor)
    device_classes = {descriptor[1] for descriptor in descriptors}
    if len(device_classes) != 1:
        # Preserve the explicitly supported unitless sensor-state composition
        # when the new per-source form replaces the old combined selector.
        if all(entity_id.startswith("sensor.") for entity_id in entity_ids):
            return _sensor_conversion_choices(entity_ids, hass).get("state")
        return None
    conversions = {descriptor[4] for descriptor in descriptors}
    if conversions <= {"direct", "percent_clamped"}:
        conversion = "percent_clamped" if "percent_clamped" in conversions else "direct"
    elif len(conversions) == 1:
        conversion = conversions.pop()
    else:
        return None
    source_units = []
    for entity_id, descriptor in zip(entity_ids, descriptors, strict=True):
        state = hass.states.get(entity_id)
        unit_attribute, fallback_unit = descriptor[2], descriptor[3]
        source_units.append(
            state.attributes.get(unit_attribute) or fallback_unit
            if state is not None and unit_attribute
            else fallback_unit
        )
    device_class = device_classes.pop()
    profile = _sensor_unit_conversion_transforms(source_units, device_class)
    if profile is None:
        if all(entity_id.startswith("sensor.") for entity_id in entity_ids):
            return _sensor_conversion_choices(entity_ids, hass).get("state")
        return None
    unit, transforms = profile
    return (
        entity_ids,
        tuple(descriptor[0] for descriptor in descriptors),
        device_class,
        None,
        unit,
        conversion,
        transforms,
    )


def _selected_sensor_conversion_choice(
    entity_ids: Collection[str], hass, user_input: Mapping[str, Any], choices: Mapping
):
    """Read either one source choice or a validated per-source selection."""
    entity_ids = tuple(entity_ids)
    if len(entity_ids) > 1:
        # Preserve an in-progress flow opened by an older frontend that still
        # submits the former combined conversion selector.
        if (legacy_choice := user_input.get(CONF_SENSOR_CONVERSION)) in choices:
            return choices[legacy_choice]
        return _sensor_conversion_choice_from_source_selections(
            entity_ids, hass, user_input
        )
    return choices.get(user_input.get(CONF_SENSOR_CONVERSION))


def _cross_domain_sensor_conversion_choices(
    entity_ids: tuple[str, ...], hass=None
) -> dict[
    str,
    tuple[
        tuple[str, ...],
        tuple[str, ...],
        str,
        None,
        str,
        str,
        tuple[tuple[float, float], ...],
    ],
]:
    """Return safe sensor conversions for differently-shaped source domains."""
    if len({entity_id.split(".", 1)[0] for entity_id in entity_ids}) < 2:
        return {}

    source_properties = [
        _typed_measurement_properties(entity_id, hass) for entity_id in entity_ids
    ]
    known_classes = [set(properties) for properties in source_properties if properties]
    if not known_classes:
        return {}

    choices = {}
    for device_class in sorted(set.intersection(*known_classes)):
        descriptors = [
            properties.get(device_class)
            if properties is not None
            else ("state", "unit_of_measurement", "", "direct")
            for properties in source_properties
        ]
        if any(descriptor is None for descriptor in descriptors):
            continue
        source_attributes = tuple(descriptor[0] for descriptor in descriptors)
        conversions = {descriptor[3] for descriptor in descriptors}
        if conversions <= {"direct", "percent_clamped"}:
            conversion = "percent_clamped" if "percent_clamped" in conversions else "direct"
        elif len(conversions) == 1:
            conversion = conversions.pop()
        else:
            continue

        if hass is None:
            unit = next((descriptor[2] for descriptor in descriptors if descriptor[2]), "")
            transforms = tuple((1.0, 0.0) for _entity_id in entity_ids)
        else:
            source_units = [
                (
                    state.attributes.get(descriptor[1]) or descriptor[2]
                    if descriptor[1]
                    else descriptor[2]
                )
                for state, descriptor in zip(
                    (hass.states.get(entity_id) for entity_id in entity_ids),
                    descriptors,
                    strict=True,
                )
            ]
            profile = _sensor_unit_conversion_transforms(source_units, device_class)
            if profile is None:
                continue
            unit, transforms = profile
        choices[device_class] = (
            entity_ids,
            source_attributes,
            device_class,
            None,
            unit,
            conversion,
            transforms,
        )
    return choices


def _sensor_conversion_choices(
    entity_ids: Collection[str],
    hass=None,
) -> dict[
    str,
    tuple[
        tuple[str, ...],
        str | tuple[str, ...],
        str | None,
        str | None,
        str | None,
        str,
        tuple[tuple[float, float], ...],
    ],
]:
    """Return sensor measurements safely extractable from selected sources."""
    entity_ids = tuple(entity_ids)
    if hass is not None and any(
        hass.states.get(entity_id) is None for entity_id in entity_ids
    ):
        return {}
    choices = {}
    if len(entity_ids) > 1:
        sensor_state_sources = all(
            entity_id.split(".", 1)[0] == "sensor" for entity_id in entity_ids
        )
        if (
            hass is not None
            and sensor_state_sources
            and not _sensor_state_sources_support_numeric_conversion(entity_ids, hass)
        ):
            return {}
        per_source = []
        for entity_id in entity_ids:
            domain = entity_id.split(".", 1)[0]
            per_source.append(
                {
                    attribute: (device_class, unit_attribute, fallback_unit, conversion)
                    for attribute, device_class, unit_attribute, fallback_unit, conversion in _SENSOR_CONVERSION_PROPERTIES.get(
                        domain, ()
                    )
                }
            )
        common_attributes = (
            set.intersection(*(set(values) for values in per_source))
            if per_source
            else set()
        )
        for attribute in sorted(common_attributes):
            properties = [values[attribute] for values in per_source]
            if len(set(properties)) == 1:
                device_class, unit_attribute, fallback_unit, conversion = properties[0]
                if hass is not None:
                    source_classes = []
                    source_units = []
                    for entity_id in entity_ids:
                        state = hass.states.get(entity_id)
                        source_class = device_class
                        if source_class is None and attribute == "state" and state:
                            source_class = state.attributes.get("device_class")
                            if aq_options.infer_quantity(state) in aq_options.VOC_QUANTITIES:
                                source_class = aq_options.VOC_QUANTITIES[0]
                        unit = fallback_unit
                        if unit_attribute and state:
                            unit = state.attributes.get(unit_attribute) or fallback_unit
                        source_classes.append(aq_options.canonical_quantity(source_class) or None)
                        source_units.append(unit or None)
                    unit_profile = _sensor_unit_conversion_transforms(
                        source_units,
                        str(source_classes[0])
                        if len(set(source_classes)) == 1
                        else None,
                    )
                    if len(set(source_classes)) != 1 or unit_profile is None:
                        # Different physical measurements cannot truthfully
                        # retain either source's device class or unit.  They
                        # can nevertheless be intentionally combined as a
                        # numeric, unitless virtual sensor.  Keep this escape
                        # hatch limited to sensor state values: native
                        # attributes from unrelated domains still need an
                        # explicit compatible property contract.
                        if attribute != "state" or not sensor_state_sources:
                            continue
                        device_class = None
                        unit_attribute = None
                        fallback_unit = None
                        transforms = tuple((1.0, 0.0) for _entity_id in entity_ids)
                    else:
                        device_class = source_classes[0]
                        fallback_unit, transforms = unit_profile
                else:
                    transforms = tuple((1.0, 0.0) for _entity_id in entity_ids)
                choices[attribute] = (
                    entity_ids,
                    attribute,
                    device_class,
                    unit_attribute,
                    fallback_unit,
                    conversion,
                    transforms,
                )
        choices.update(
            {
                device_class: choice
                for device_class, choice in _cross_domain_sensor_conversion_choices(
                    entity_ids, hass
                ).items()
                if device_class not in choices
            }
        )
        return choices
    for entity_id in entity_ids:
        domain = entity_id.split(".", 1)[0]
        if domain == "sensor" and not (
            hass is not None
            and aq_options.infer_quantity(hass.states.get(entity_id))
            in (*aq_options.VOC_QUANTITIES, "formaldehyde")
        ):
            # A single sensor already copies its state, class, state class, and
            # unit through the normal helper path. Avoid forcing text, enum,
            # timestamp, and restored sensors through numeric measurement UI.
            continue
        for (
            attribute,
            device_class,
            unit_attribute,
            fallback_unit,
            conversion,
        ) in _SENSOR_CONVERSION_PROPERTIES.get(domain, ()):
            key = f"{entity_id}:{attribute}"
            transforms = ((1.0, 0.0),)
            if hass is not None and unit_attribute:
                state = hass.states.get(entity_id)
                if attribute == "state" and state is not None:
                    quantity = aq_options.infer_quantity(state)
                    if quantity in aq_options.VOC_QUANTITIES:
                        device_class = aq_options.VOC_QUANTITIES[0]
                    elif quantity == "formaldehyde":
                        device_class = quantity
                source_unit = (
                    state.attributes.get(unit_attribute) if state else None
                ) or fallback_unit
                if (
                    unit_profile := _sensor_unit_conversion_transforms(
                        (source_unit,), device_class
                    )
                ) is not None:
                    fallback_unit, transforms = unit_profile
                elif device_class in aq_options.VOC_QUANTITIES:
                    continue
            choices[key] = (
                (entity_id,),
                attribute,
                device_class,
                unit_attribute,
                fallback_unit,
                conversion,
                transforms,
            )
    return choices


def _binary_sensor_conversion_choices(
    entity_ids: Collection[str],
) -> dict[str, tuple[str, str, str | None]]:
    """Return boolean state/attribute conversions common to every source."""
    entity_ids = tuple(entity_ids)
    if entity_ids and all(
        entity_id.split(".", 1)[0] in BOOLEAN_SOURCE_DOMAINS for entity_id in entity_ids
    ):
        return {"state": ("\n".join(entity_ids), "state", None)}
    return {}


def _sensor_conversion_schema(
    choices: Mapping[
        str,
        tuple[
            tuple[str, ...],
            str | tuple[str, ...],
            str | None,
            str | None,
            str,
            str,
            tuple[tuple[float, float], ...],
        ],
    ],
    default_aggregation: str = SENSOR_AGGREGATION_AVERAGE,
    submitted: Mapping[str, Any] | None = None,
    current_defaults: Mapping[str, Any] | None = None,
) -> vol.Schema:
    """Choose the source measurement to expose through the virtual sensor."""
    submitted = submitted or {}
    default_aggregation = submitted.get(CONF_SENSOR_AGGREGATION, default_aggregation)
    entity_ids = next(iter(choices.values()))[0] if choices else ()
    if len(entity_ids) > 1:
        preferred = next(iter(choices.values()))[1]
        preferred = preferred if isinstance(preferred, tuple) else (preferred,) * len(entity_ids)
        schema = {}
        for index, entity_id in enumerate(entity_ids):
            source_options = [
                {
                    "value": attribute,
                    "label": f"{entity_id} · {attribute.replace('_', ' ').title()}",
                }
                for attribute in _sensor_source_conversion_choices(entity_id).keys()
            ]
            if not source_options:
                continue
            selected = preferred[index]
            # Recover the source attribute from our generated helper when
            # reopening an existing entity. Custom templates keep the safe
            # compatible default unless the source reference is unambiguous.
            template = str((current_defaults or {}).get(CONF_VALUE_TEMPLATE, ""))
            referenced = [
                option["value"] for option in source_options
                if (
                    f"states({entity_id!r})"
                    if option["value"] == "state"
                    else f"state_attr({entity_id!r}, {option['value']!r})"
                ) in template
            ]
            if len(referenced) == 1:
                selected = referenced[0]
            schema[
                vol.Optional(
                    _sensor_source_conversion_field(index),
                    default=submitted.get(
                        _sensor_source_conversion_field(index), selected
                    ),
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=source_options,
                    translation_key="sensor_conversion",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        if default_aggregation not in SENSOR_AGGREGATIONS:
            default_aggregation = SENSOR_AGGREGATION_AVERAGE
        schema[
            vol.Required(CONF_SENSOR_AGGREGATION, default=default_aggregation)
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(SENSOR_AGGREGATIONS),
                translation_key="sensor_aggregation",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
        # Accept the former combined key for flows opened before an upgrade.
        return _complete_form_schema(vol.Schema(schema, extra=vol.ALLOW_EXTRA))
    options = [
        {
            "value": key,
            "label": (
                f"{', '.join(entity_ids)} · "
                f"{(_device_class or 'measurement' if isinstance(attribute, tuple) else attribute).replace('_', ' ').title()}"
            ),
        }
        for key, (
            entity_ids,
            attribute,
            _device_class,
            _unit_attribute,
            _fallback,
            _conversion,
            _factors,
        ) in choices.items()
    ]
    schema = {
        vol.Required(
            CONF_SENSOR_CONVERSION,
            default=submitted.get(CONF_SENSOR_CONVERSION, options[0]["value"]),
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=options,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
    }
    if any(len(choice[0]) > 1 for choice in choices.values()):
        if default_aggregation not in SENSOR_AGGREGATIONS:
            default_aggregation = SENSOR_AGGREGATION_AVERAGE
        schema[
            vol.Required(
                CONF_SENSOR_AGGREGATION,
                default=default_aggregation,
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(SENSOR_AGGREGATIONS),
                translation_key="sensor_aggregation",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
    return _complete_form_schema(vol.Schema(schema))


def _sensor_aggregation_from_defaults(defaults: Mapping[str, Any]) -> str:
    """Recover the generated multi-source aggregation for an edit form."""
    template = str(defaults.get(CONF_VALUE_TEMPLATE, ""))
    markers = (
        ("{% set threshold =", SENSOR_AGGREGATION_AVERAGE),
        ("ns.values[0] if ns.values", "first_available"),
        ("ns.values | min", "minimum"),
        ("ns.values | max", "maximum"),
        ("ns.values | sum", "sum"),
        ("{% set middle = count // 2 %}", "median"),
    )
    return next(
        (aggregation for marker, aggregation in markers if marker in template),
        SENSOR_AGGREGATION_AVERAGE,
    )


def _sensor_conversion_value_expression(
    entity_id: str,
    attribute: str,
    conversion: str,
    transform: tuple[float, float] = (1.0, 0.0),
) -> str:
    """Build one nullable numeric expression for a converted sensor source."""
    source_value = (
        f"states({entity_id!r})"
        if attribute == "state"
        else f"state_attr({entity_id!r}, {attribute!r})"
    )
    raw_numeric_value = f"{source_value} | float(none)"
    scale, offset = transform
    numeric_value = raw_numeric_value
    if scale != 1.0:
        numeric_value = f"(({numeric_value}) * {scale!r})"
    if offset != 0.0:
        numeric_value = f"(({numeric_value}) + {offset!r})"
    if transform != (1.0, 0.0):
        numeric_value = (
            f"(({numeric_value}) if ({raw_numeric_value}) is not none else none)"
        )
    if conversion == "brightness_percent":
        return (
            f"0 if is_state({entity_id!r}, 'off') else "
            f"([0, ((({numeric_value}) / 255 * 100) | round(1)), 100] "
            f"| sort)[1] "
            f"if is_state({entity_id!r}, 'on') and ({numeric_value}) is not none else none"
        )
    if conversion == "fraction_percent":
        return (
            f"([0, ((({numeric_value}) * 100) | round(1)), 100] | sort)[1] "
            f"if ({numeric_value}) is not none else none"
        )
    if conversion == "percent_clamped":
        return (
            f"([0, ({numeric_value}), 100] | sort)[1] "
            f"if ({numeric_value}) is not none else none"
        )
    return numeric_value


def _sensor_conversion_aggregation_template(
    expressions: list[str], aggregation: str
) -> str:
    """Build a finite-value aggregation template for converted sources."""
    if aggregation not in SENSOR_AGGREGATIONS:
        raise ValueError("unsupported sensor aggregation")
    if aggregation == SENSOR_AGGREGATION_AVERAGE:
        return _robust_average_helper_template(expressions)

    collect = (
        "{% set ns = namespace(values=[]) %}"
        "{% for raw_value in ["
        + ", ".join(expressions)
        + "] %}{% set value = raw_value | float(none) %}"
        "{% if raw_value | is_number and value is not none %}"
        "{% set ns.values = ns.values + [value] %}"
        "{% endif %}{% endfor %}"
    )
    if aggregation == "first_available":
        return collect + "{{ ns.values[0] if ns.values else none }}"
    if aggregation == "sum":
        return collect + "{{ (ns.values | sum) if ns.values else none }}"
    if aggregation == "minimum":
        return collect + "{{ (ns.values | min) if ns.values else none }}"
    if aggregation == "maximum":
        return collect + "{{ (ns.values | max) if ns.values else none }}"
    return (
        collect + "{% set ordered = ns.values | sort %}"
        "{% set count = ordered | count %}"
        "{% set middle = count // 2 %}"
        "{{ (ordered[middle] if count % 2 else "
        "(ordered[middle - 1] + ordered[middle]) / 2) if count else none }}"
    )


def _aggregate_sensor_conversion_values(
    values: list[float], aggregation: str
) -> float | None:
    """Calculate the initial value using the same config-flow aggregation."""
    if not values:
        return None
    if aggregation == SENSOR_AGGREGATION_AVERAGE:
        values = _filtered_numeric_values(values)
        return sum(values) / len(values) if values else None
    if aggregation == "first_available":
        return values[0]
    if aggregation == "sum":
        return sum(values)
    if aggregation == "minimum":
        return min(values)
    if aggregation == "maximum":
        return max(values)
    if aggregation == "median":
        ordered = sorted(values)
        middle = len(ordered) // 2
        return (
            ordered[middle]
            if len(ordered) % 2
            else (ordered[middle - 1] + ordered[middle]) / 2
        )
    raise ValueError("unsupported sensor aggregation")


def _convert_sensor_numeric_value(
    value: Any,
    conversion: str,
    transform: tuple[float, float] = (1.0, 0.0),
) -> float | None:
    """Normalize one source value exactly as the generated Jinja helper does."""
    try:
        numeric_value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric_value):
        return None
    scale, offset = transform
    numeric_value = numeric_value * scale + offset
    if conversion == "brightness_percent":
        numeric_value = round(numeric_value / 255 * 100, 1)
    elif conversion == "fraction_percent":
        numeric_value = round(numeric_value * 100, 1)
    if conversion in {
        "brightness_percent",
        "fraction_percent",
        "percent_clamped",
    }:
        numeric_value = min(max(numeric_value, 0), 100)
    return numeric_value


def _apply_sensor_conversion_defaults(
    hass,
    defaults: Mapping[str, Any],
    choice: tuple[
        tuple[str, ...],
        str | tuple[str, ...],
        str | None,
        str | None,
        str,
        str,
        tuple[tuple[float, float], ...],
    ],
    aggregation: str = SENSOR_AGGREGATION_AVERAGE,
) -> dict[str, Any]:
    """Replace generic source-state copying with a typed attribute helper."""
    (
        entity_ids,
        attribute,
        device_class,
        unit_attribute,
        fallback_unit,
        conversion,
        transforms,
    ) = choice
    result = dict(defaults)
    source_attributes = (
        attribute
        if isinstance(attribute, tuple)
        else tuple(attribute for _entity_id in entity_ids)
    )
    state = hass.states.get(entity_ids[0])
    # The generated template below tracks and converts source values.  Do not
    # snapshot those values into the new entity's initial state: it can be
    # visible before the first template render and must be a stable minimum.
    result[CONF_INITIAL_VALUE] = "0"
    expressions = [
        _sensor_conversion_value_expression(
            entity_id, source_attribute, conversion, transform
        )
        for entity_id, source_attribute, transform in zip(
            entity_ids, source_attributes, transforms, strict=True
        )
    ]
    raw_expressions = [
        (
            f"states({entity_id!r})"
            if source_attribute == "state"
            else f"state_attr({entity_id!r}, {source_attribute!r})"
        )
        for entity_id, source_attribute in zip(
            entity_ids, source_attributes, strict=True
        )
    ]
    if device_class in aq_options.VOC_QUANTITIES:
        # Follow live unit changes; a saved scale must not reinterpret new units.
        expressions = [
            f"((({raw} | float) * {aq_options.VOC_MG_FACTORS!r}.get({aq_options.source_unit_expression(repr(source_id))}, 0)) | round(12) "
            f"if is_number({raw}) and {aq_options.source_unit_expression(repr(source_id))} in {list(aq_options.VOC_MG_FACTORS)!r} "
            f"and state_attr({source_id!r}, 'device_class') in {[None, '', *aq_options.VOC_QUANTITIES]!r} else none)"
            for source_id, raw in zip(entity_ids, raw_expressions, strict=True)
        ]
    elif device_class == "conductivity":
        converter = SENSOR_UNIT_CONVERTERS.get("conductivity")
        factors = {
            str(unit): converter.convert(1.0, unit, fallback_unit)
            for unit in sorted(converter.VALID_UNITS)
        } if converter and fallback_unit in converter.VALID_UNITS else {}
        expressions = [
            f"((({raw} | float) * {factors!r}.get({aq_options.source_unit_expression(repr(source_id))}, 0)) | round(12) "
            f"if is_number({raw}) and ({raw} | float) >= 0 "
            f"and {aq_options.source_unit_expression(repr(source_id))} in {list(factors)!r} "
            f"and state_attr({source_id!r}, 'device_class') == 'conductivity' else none)"
            for source_id, raw in zip(entity_ids, raw_expressions, strict=True)
        ]
    availability_expressions = raw_expressions
    if device_class in (*aq_options.VOC_QUANTITIES, "conductivity"):
        availability_expressions = expressions
    elif conversion == "brightness_percent":
        availability_expressions = [f"({expression})" for expression in expressions]
    result[CONF_AVAILABILITY_TEMPLATE] = (
        "{{ (["
        + ", ".join(f"{expression} | is_number" for expression in availability_expressions)
        + "] | select | list | count) > 0 }}"
    )
    if len(expressions) > 1:
        result[CONF_VALUE_TEMPLATE] = _sensor_conversion_aggregation_template(
            expressions,
            aggregation,
        )
    else:
        result[CONF_VALUE_TEMPLATE] = f"{{{{ {expressions[0]} }}}}"
    options: dict[str, Any] = (
        {CONF_UNIT_OF_MEASUREMENT: fallback_unit} if fallback_unit else {}
    )
    options["state_class"] = "measurement"
    if device_class:
        options[CONF_CLASS] = device_class
    elif len(entity_ids) == 1 and attribute == "state" and state is not None:
        source_class = state.attributes.get("device_class")
        if isinstance(source_class, str) and source_class.strip():
            options[CONF_CLASS] = source_class
    if (len(entity_ids) == 1 and unit_attribute and state is not None
            and device_class not in (*aq_options.VOC_QUANTITIES, "formaldehyde")):
        unit = state.attributes.get(unit_attribute)
        if isinstance(unit, str) and unit.strip():
            unit_profile = _sensor_unit_conversion_profile((unit,))
            options[CONF_UNIT_OF_MEASUREMENT] = (
                unit_profile[0] if unit_profile is not None else unit
            )
    # A direct cumulative-meter alias must retain its statistics contract.
    # Averaging multiple meters does not establish a monotonic total, so only
    # preserve the source class for one unmodified state measurement.
    if (
        (len(entity_ids) == 1 or aggregation == "sum")
        and all(attribute == "state" for attribute in source_attributes)
        and state is not None
        and options.get(CONF_CLASS) in {"energy", "gas", "water"}
        and state.attributes.get("state_class") in {"total", "total_increasing"}
        and all(
            hass.states.get(source_id) is not None
            and hass.states.get(source_id).attributes.get("state_class")
            == state.attributes["state_class"]
            for source_id in entity_ids
        )
    ):
        options["state_class"] = state.attributes["state_class"]
        if len(entity_ids) > 1:
            # Missing one meter must not publish a partial sum and be mistaken
            # for a counter reset by HA statistics or the Matter controller.
            result[CONF_AVAILABILITY_TEMPLATE] = (
                "{{ " + " and ".join(
                    f"({expression} | is_number)" for expression in raw_expressions
                ) + " }}"
            )
    result[CONF_DOMAIN_OPTIONS_JSON] = _json_default(options)
    native_templates = dict(result.get(CONF_NATIVE_VALUE_TEMPLATES, {}))
    native_templates["device_class"] = _literal_template(options.get(CONF_CLASS))
    native_templates["native_unit_of_measurement"] = _literal_template(
        options.get(CONF_UNIT_OF_MEASUREMENT)
    )
    native_templates["state_class"] = _literal_template(options["state_class"])
    result[CONF_NATIVE_VALUE_TEMPLATES] = native_templates
    result[CONF_ENTITY_NAME] = (
        f"{result.get(CONF_ENTITY_NAME, _fallback_entity_name(entity_ids[0]))} "
        f"{(device_class or 'measurement' if isinstance(attribute, tuple) else attribute).replace('_', ' ').title()}"
    )
    return result


def _formaldehyde_unit_upgrade_choice(hass, defaults: Mapping):
    """Offer a safe repair only for a legacy m³ virtual HCHO sensor.

    A bare cubic-metre unit is not a formaldehyde concentration.  We require
    one live, unambiguous HCHO source with a convertible concentration unit,
    then reuse the normal typed-sensor helper so the value and unit change as
    one operation.
    """
    if defaults.get(CONF_PLATFORM) != "sensor":
        return None
    entity_id = defaults.get(ATTR_ENTITY_ID)
    current = hass.states.get(entity_id) if isinstance(entity_id, str) else None
    if current is None or aq_options.normalize_unit(
        current.attributes.get(CONF_UNIT_OF_MEASUREMENT)
    ) != "m³":
        return None
    sources = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))
    if len(sources) != 1:
        return None
    source = hass.states.get(sources[0])
    if source is None or aq_options.infer_quantity(source) != "formaldehyde":
        return None
    choices = _sensor_conversion_choices(sources, hass)
    return next((choice for choice in choices.values()
                 if choice[2] == "formaldehyde" and choice[4] == "μg/m³"), None)


BOOLEAN_SOURCE_DOMAINS = {
    "binary_sensor",
    "fan",
    "humidifier",
    "input_boolean",
    "light",
    "lock",
    "remote",
    "siren",
    "switch",
}
BOOLEAN_TRUE_STATES = {"1", "on", "open", "true", "unlocked", "yes"}
BOOLEAN_FALSE_STATES = {"0", "closed", "false", "locked", "no", "off"}
NUMBER_SOURCE_DOMAINS = {"counter", "input_number", "number"}
DATE_SOURCE_DOMAINS = {"date"}
TIME_SOURCE_DOMAINS = {"time"}
DATETIME_SOURCE_DOMAINS = {"datetime"}
ENUM_SOURCE_DOMAINS = {"input_select", "select"}
LOCATION_SOURCE_DOMAINS = {"device_tracker", "geolocation", "person"}
LOCATION_HELPER_DISTANCE_METERS = 300
LOCATION_HELPER_PRIORITY_WINDOW_SECONDS = 30 * 60
PRESENCE_MOTION_CLEAR_DELAY_SECONDS = 5 * 60
MOTION_HOLD_MINUTES_MAX = 24 * 60
PRESENCE_MOTION_DEVICE_CLASSES = frozenset({"motion", "presence"})
SAFETY_BOOLEAN_DEVICE_CLASSES = frozenset(
    {
        "carbon_monoxide",
        "gas",
        "moisture",
        "problem",
        "safety",
        "smoke",
    }
)
NON_MERGEABLE_SOURCE_DOMAINS = frozenset({"camera", "image"})
FIRST_KNOWN_STATE_SOURCE_DOMAINS = frozenset(
    {
        "ai_task",
        "air_quality",
        "alarm_control_panel",
        "assist_satellite",
        "button",
        "calendar",
        "climate",
        "conversation",
        "cover",
        "event",
        "image_processing",
        "infrared",
        "lawn_mower",
        "media_player",
        "notify",
        "radio_frequency",
        "scene",
        "stt",
        "tag",
        "todo",
        "tts",
        "update",
        "vacuum",
        "valve",
        "wake_word",
        "water_heater",
        "weather",
    }
)
UNKNOWN_STATES = {"", "none", "unknown", "unavailable"}
TEMPLATE_VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
JINJA_RESERVED_VARIABLE_NAMES = {
    "and",
    "as",
    "block",
    "elif",
    "else",
    "endblock",
    "endfilter",
    "endfor",
    "endif",
    "endmacro",
    "endset",
    "endwith",
    "false",
    "filter",
    "for",
    "from",
    "if",
    "import",
    "in",
    "is",
    "macro",
    "none",
    "not",
    "or",
    "set",
    "true",
    "with",
}

# These names are valid Jinja identifiers, so legacy/custom template sources
# may keep using them. Newly generated variables avoid them because they would
# shadow Home Assistant globals or per-render context.
JINJA_CONTEXT_VARIABLE_NAMES = {
    "area_devices",
    "area_entities",
    "area_id",
    "area_name",
    "areas",
    "as_datetime",
    "as_local",
    "as_timestamp",
    "closest",
    "config_entry_attr",
    "config_entry_device",
    "config_entry_entities",
    "config_entry_id",
    "cycler",
    "device_attr",
    "device_entities",
    "device_id",
    "dict",
    "distance",
    "expand",
    "floor_areas",
    "floor_devices",
    "floor_entities",
    "has_value",
    "integration_entities",
    "is_state",
    "is_state_attr",
    "issues",
    "joiner",
    "label_devices",
    "label_entities",
    "labels",
    "lipsum",
    "namespace",
    "now",
    "range",
    "state_attr",
    "states",
    "this",
    "timedelta",
    "today_at",
    "trigger",
    "utcnow",
}

CALENDAR_EVENT_SOURCE_ATTRIBUTES = frozenset(
    {
        "all_day",
        "description",
        "end_time",
        "location",
        "message",
        "start_time",
    }
)


def _options_schema(options: dict[str, Any]) -> vol.Schema:
    # Keep the primary management actions together.  The order is user-facing
    # in Home Assistant's select control: virtual entities first, then virtual
    # Devices, followed by supporting tools.
    actions = [ACTION_ADD_ENTITY]
    devices = _options_devices(options)
    has_entities = any(
        isinstance(entity, Mapping)
        for entities in devices.values()
        for entity in _entity_list_or_empty(entities)
    )
    if has_entities:
        actions.append(ACTION_EDIT_ENTITY)
        actions.append("move_entities")
    if any(_entity_list_or_empty(entities) for entities in devices.values()):
        actions.append(ACTION_DELETE_ENTITY)
    actions.append(ACTION_COPY_DEVICE)
    if devices:
        actions.append(ACTION_MANAGE_DEVICES)
        actions.append(ACTION_DELETE_DEVICE)
    if has_entities:
        actions.append(ACTION_COPY_ENTITY)
        actions.append(ACTION_REGENERATE_ENTITY_IDS)
    if patrol_camera_choices(options):
        actions.append("camera_patrol")
    actions.append(ACTION_FINISH)
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_ACTION, default=ACTION_ADD_ENTITY
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=actions,
                        translation_key="options_action",
                    ),
                ),
            }
        )
    )


def _setup_schema(
    defaults: dict[str, Any], include_entity_toggle: bool = True
) -> vol.Schema:
    # The source-device path can derive a name. Reconfigure and the manual
    # setup path still require one (the latter validates after submission).
    name_marker = vol.Optional if include_entity_toggle else vol.Required
    schema = {
        name_marker(ATTR_GROUP_NAME, default=defaults.get(ATTR_GROUP_NAME, "")): str,
    }
    if include_entity_toggle:
        schema = {
            vol.Optional("device_group_type", default=defaults.get("device_group_type", "virtual_device")): selector.SelectSelector(
                selector.SelectSelectorConfig(options=["virtual_device", "presence_fusion", "geojson_group"], translation_key="device_group_type", mode="dropdown")
            ),
            **schema,
        }
        schema[vol.Optional(CONF_ADD_FIRST_ENTITY, default=False)] = cv.boolean
        schema[vol.Optional(CONF_SOURCE_DEVICE)] = selector.DeviceSelector()
    return _complete_form_schema(vol.Schema(schema))


def _motion_hold_schema(defaults: Mapping) -> vol.Schema:
    """Build the dedicated per-entity motion-recognition settings step."""
    template = _text_default(defaults.get(CONF_VALUE_TEMPLATE))
    default_logic = defaults.get(CONF_MOTION_DETECTION_LOGIC)
    if not isinstance(default_logic, str) or default_logic not in {"majority", "two_thirds", "one_third", "any_active", "all_active"}:
        default_logic = (
            "majority" if "all_off_since" in template or " / 2" in template
            else "any_active" if "> 0" in template
            else "all_active"
        )
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_MOTION_HOLD_MINUTES,
                    default=_motion_hold_minutes_default(defaults),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=MOTION_HOLD_MINUTES_MAX,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_MOTION_DETECTION_LOGIC,
                    default=default_logic,
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["majority", "two_thirds", "one_third", "any_active", "all_active"],
                        translation_key="motion_detection_logic",
                    )
                ),
            }
        )
    )


def _is_automatic_motion_helper(defaults: Mapping) -> bool:
    """Return whether defaults contain the generated composite-motion helper."""
    if defaults.get(CONF_PLATFORM) != "binary_sensor" or defaults.get(CONF_SOURCE_DEVICE_COPY):
        return False
    return bool(_stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)))


def _apply_motion_hold_minutes(
    defaults: Mapping, value: Any, logic: Any = "majority"
) -> dict[str, Any]:
    """Apply selected motion settings while preserving user-authored helpers."""
    try:
        minutes = detection_minutes(value)
    except (TypeError, ValueError, OverflowError, vol.Invalid) as err:
        raise InvalidDomainOptions from err
    if not 0 <= minutes <= MOTION_HOLD_MINUTES_MAX:
        raise InvalidDomainOptions
    if not isinstance(logic, str) or logic not in {"majority", "two_thirds", "one_third", "any_active", "all_active"}:
        raise InvalidDomainOptions
    result = dict(defaults)
    current_logic = result.get(CONF_MOTION_DETECTION_LOGIC, "majority")
    if not isinstance(current_logic, str) or current_logic not in {"majority", "two_thirds", "one_third", "any_active", "all_active"}:
        current_logic = "majority"
    current_delay = _motion_hold_minutes_default(result) * 60
    result[CONF_MOTION_HOLD_MINUTES] = minutes
    result[CONF_MOTION_DETECTION_LOGIC] = logic
    previous = _motion_hold_schema(defaults)({})
    if (
        logic == previous[CONF_MOTION_DETECTION_LOGIC]
        and minutes == previous[CONF_MOTION_HOLD_MINUTES]
    ):
        return result
    source_entities = _stored_entity_ids(result.get(CONF_SOURCE_ENTITIES_TEXT))
    variables, seen = [], set()
    for entity_id in source_entities:
        variables.append(_source_variable_name(entity_id, seen))
    current_template = _text_default(result.get(CONF_VALUE_TEMPLATE))
    legacy_all_active_template = "{{ " + " and ".join(
        f"(({name} | lower) in ['1', 'on', 'open', 'true', 'unlocked', 'yes'])"
        for name in variables
    ) + " }}"
    if current_template == _presence_motion_helper_template(
        source_entities, variables, "motion", current_delay, current_logic
    ):
        result[CONF_VALUE_TEMPLATE] = _presence_motion_helper_template(
            source_entities, variables, "motion", minutes * 60, logic
        )
    elif current_template in {
        *(_binary_detection_helper_template(variables, mode) for mode in (
            "majority", "two_thirds", "one_third", "any_active", "all_active"
        )),
        _presence_motion_helper_template(source_entities, variables, "presence"),
        _safety_boolean_helper_template(variables),
        "{{ " + variables[0] + " }}" if len(variables) == 1 else "",
        legacy_all_active_template,
    }:
        result[CONF_VALUE_TEMPLATE] = _binary_detection_helper_template(variables, logic)
    return result


def _normalized_group_name(value) -> str:
    """Return a non-empty Device group name without accidental whitespace."""
    if not isinstance(value, str):
        raise MissingGroupName
    name = value.strip()
    if not name:
        raise MissingGroupName
    return name


def _flatten_entity_form_sections(user_input: Mapping | None) -> dict[str, Any]:
    """Return sectioned entity form data in the persisted flat shape."""
    flattened = dict(user_input or {})
    section_values = {}
    for section_name in (
        CONF_DEVICE_DETAILS,
        CONF_DOMAIN_SETTINGS,
        CONF_DAWARICH_SETTINGS,
        CONF_LOCAL_PRESENCE_SETTINGS,
        CONF_ADVANCED_SETTINGS,
    ):
        values = flattened.pop(section_name, None)
        if isinstance(values, Mapping):
            section_values.update(values)
    # Flat values win for compatibility with flows opened before an integration
    # reload changed these controls into sections.
    section_values.update(flattened)
    # The frontend receives structured advanced values as visible YAML text
    # areas. Normalize valid YAML back to its native shape for existing flow
    # logic, while retaining malformed text so validation can show its error.
    for field_name in (
        CONF_TEMPLATE_SOURCES_JSON,
        CONF_EVENT_HOOKS_JSON,
        CONF_ATTRIBUTES_JSON,
        CONF_ATTRIBUTE_SOURCES_JSON,
        CONF_ATTRIBUTE_TEMPLATES_JSON,
        CONF_NATIVE_TEMPLATES_JSON,
        CONF_COMMAND_ACTIONS_JSON,
        CONF_DOMAIN_OPTIONS_JSON,
        CONF_POLYGON_GEOJSON_JSON,
        CONF_POLYGON_TRACKER_RULES_JSON,
        CONF_POLYGON_ESPRESENSE_ANCHORS_JSON,
    ):
        if field_name in section_values:
            section_values[field_name] = _yaml_editor_default(
                section_values[field_name]
            )
    return section_values


def _literal_template(value: Any) -> str:
    """Render a static native value as an editable Jinja literal."""
    return "{{ " + repr(_json_safe(_plain_options(value))) + " }}"


def _climate_temperature_step_default(defaults: Mapping) -> str:
    """Virtual climates always expose whole-degree temperature requests."""
    return "1"


def _matter_air_quality_default(defaults: Mapping) -> str:
    """Return the direct Matter level when the stored template is static."""
    template = _native_template_mapping(defaults.get(CONF_NATIVE_VALUE_TEMPLATES)).get(
        "air_quality", ""
    )
    if isinstance(template, str):
        match = re.fullmatch(
            r"\s*\{\{\s*(['\"])(unknown|good|fair|moderate|poor|very_poor|extremely_poor)\1\s*\}\}\s*",
            template,
        )
        if match:
            return match.group(2)
    return "source"


def _matter_air_quality_schema(default: str = "source") -> vol.Schema:
    """Build the dedicated Matter aggregate-air-quality step."""
    return vol.Schema(
        {
            vol.Required(CONF_MATTER_AIR_QUALITY, default=default): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(MATTER_AIR_QUALITY_LEVELS),
                    translation_key="matter_air_quality",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


def _native_template_defaults(
    platform: str,
    defaults: Mapping,
) -> dict[str, str]:
    """Build complete native Jinja defaults and migrate old static fields."""
    configured = defaults.get(CONF_NATIVE_VALUE_TEMPLATES)
    configured = _native_template_mapping(configured)
    legacy_aliases = LEGACY_STATIC_NATIVE_FIELD_ALIASES.get(platform, {})
    fallback_values = DOMAIN_NATIVE_TEMPLATE_DEFAULT_VALUES.get(platform, {})
    result = {}
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()):
        template = configured.get(property_name, "").strip()
        if template:
            result[property_name] = template
            continue

        legacy_names = [property_name]
        legacy_names.extend(
            field_name
            for field_name, native_name in legacy_aliases.items()
            if native_name == property_name
        )
        legacy_value = next(
            (
                defaults[field_name]
                for field_name in legacy_names
                if field_name in defaults
            ),
            fallback_values.get(property_name, _MISSING_NATIVE_DEFAULT),
        )
        result[property_name] = (
            _literal_template(legacy_value)
            if legacy_value is not _MISSING_NATIVE_DEFAULT
            else ""
        )
    return result


def _prefill_frigate_camera_stream(hass, defaults: dict[str, Any]) -> dict[str, Any]:
    """Fill only an absent/blank camera stream editor from verified Frigate metadata."""
    if hass is None or defaults.get(CONF_PLATFORM) != "camera":
        return defaults
    native = defaults.get(CONF_NATIVE_VALUE_TEMPLATES, {})
    if not isinstance(native, Mapping):
        return defaults
    value = native.get("stream_source")
    if value is not None and (not isinstance(value, str) or value.strip()):
        return defaults
    try:
        legacy = _parse_native_templates(defaults.get(CONF_NATIVE_TEMPLATES_JSON))
        options = _parse_domain_options(defaults.get(CONF_DOMAIN_OPTIONS_JSON))
    except InvalidJson:
        return defaults
    if legacy.get("stream_source") or options.get("stream_source") or defaults.get("stream_source"):
        return defaults
    sources = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))
    if not sources and isinstance(options.get("source_entity"), str):
        sources = [options["source_entity"]]
    if len(sources) != 1 or not (url := frigate_camera_stream_url(hass, sources[0])):
        return defaults
    return {**defaults, CONF_NATIVE_VALUE_TEMPLATES: {**native, "stream_source": _literal_template(url)}}


def _entity_schema(defaults: dict[str, Any] | None = None, *, hass=None, include_tracking=True) -> vol.Schema:
    defaults = _flatten_entity_form_sections(defaults)
    defaults = _prefill_frigate_camera_stream(hass, defaults)
    platform = defaults.get(CONF_PLATFORM, DEFAULT_ENTITY_DOMAIN)
    managed_native_properties = set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()))
    if managed_native_properties and CONF_NATIVE_VALUE_TEMPLATES not in defaults:
        try:
            stored_templates = _parse_native_templates(
                defaults.get(CONF_NATIVE_TEMPLATES_JSON)
            )
        except InvalidJson:
            stored_templates = {}
        defaults[CONF_NATIVE_VALUE_TEMPLATES] = {
            property_name: template_value
            for property_name, template_value in stored_templates.items()
            if property_name in managed_native_properties
        }
        if stored_templates:
            defaults[CONF_NATIVE_TEMPLATES_JSON] = _json_default(
                {
                    property_name: template_value
                    for property_name, template_value in stored_templates.items()
                    if property_name not in managed_native_properties
                }
            )
    entity_name = defaults.get(CONF_ENTITY_NAME, "")
    default_entity_id = defaults.get(ATTR_ENTITY_ID) or _default_virtual_entity_id_for_sources(
        platform,
        entity_name,
        _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)),
        defaults.get(CONF_DEVICE_NAME, ""),
    )
    device_details_schema = vol.Schema(
        {
            vol.Optional(CONF_DEVICE_ID, default=defaults.get(CONF_DEVICE_ID, "")): str,
            vol.Optional(
                CONF_DEVICE_MANUFACTURER,
                default=defaults.get(CONF_DEVICE_MANUFACTURER, ""),
            ): str,
            vol.Optional(
                CONF_DEVICE_MODEL, default=defaults.get(CONF_DEVICE_MODEL, "")
            ): str,
            vol.Optional(
                CONF_DEVICE_SW_VERSION, default=defaults.get(CONF_DEVICE_SW_VERSION, "")
            ): str,
            vol.Optional(
                CONF_DEVICE_HW_VERSION, default=defaults.get(CONF_DEVICE_HW_VERSION, "")
            ): str,
            vol.Optional(
                CONF_DEVICE_SERIAL_NUMBER,
                default=defaults.get(CONF_DEVICE_SERIAL_NUMBER, ""),
            ): str,
            vol.Optional(
                CONF_DEVICE_CONFIGURATION_URL,
                default=defaults.get(CONF_DEVICE_CONFIGURATION_URL, ""),
            ): str,
            vol.Optional(
                CONF_DEVICE_SUGGESTED_AREA,
                default=defaults.get(CONF_DEVICE_SUGGESTED_AREA, ""),
            ): str,
            vol.Optional(
                CONF_DEVICE_VIA_DEVICE_ID,
                default=defaults.get(CONF_DEVICE_VIA_DEVICE_ID, ""),
            ): selector.DeviceSelector(),
        }
    )
    advanced_schema = {
        vol.Optional(
            CONF_DIAGNOSTIC_ATTRIBUTES,
            default=_multiline_list_default(defaults.get(CONF_DIAGNOSTIC_ATTRIBUTES, [])),
        ): MULTILINE_TEXT_SELECTOR,
        vol.Optional(
            CONF_DIAGNOSTIC_INTERVAL,
            default=defaults.get(CONF_DIAGNOSTIC_INTERVAL, DEFAULT_DIAGNOSTIC_INTERVAL),
        ): PULL_INTERVAL_SELECTOR,
        vol.Optional(
            CONF_DIAGNOSTIC_DETAILS, default=defaults.get(CONF_DIAGNOSTIC_DETAILS, True),
        ): cv.boolean,
        vol.Optional(
            CONF_ATTRIBUTE_CLEANUP_INTERVAL,
            default=defaults.get(CONF_ATTRIBUTE_CLEANUP_INTERVAL, 0),
        ): PULL_INTERVAL_SELECTOR,
        _editable_optional(
            CONF_TEMPLATE_SOURCES_JSON,
            _yaml_text_editor_default(defaults.get(CONF_TEMPLATE_SOURCES_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_EVENT_HOOKS_JSON,
            _yaml_text_editor_default(defaults.get(CONF_EVENT_HOOKS_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_ATTRIBUTES_JSON,
            _yaml_text_editor_default(defaults.get(CONF_ATTRIBUTES_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_ATTRIBUTE_SOURCES_JSON,
            _yaml_text_editor_default(defaults.get(CONF_ATTRIBUTE_SOURCES_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_ATTRIBUTE_TEMPLATES_JSON,
            _yaml_text_editor_default(defaults.get(CONF_ATTRIBUTE_TEMPLATES_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_COMMAND_ACTIONS_JSON,
            _yaml_text_editor_default(defaults.get(CONF_COMMAND_ACTIONS_JSON)),
        ): YAML_TEXT_SELECTOR,
        _editable_optional(
            CONF_DOMAIN_OPTIONS_JSON,
            _yaml_text_editor_default(defaults.get(CONF_DOMAIN_OPTIONS_JSON)),
        ): YAML_TEXT_SELECTOR,
    }
    if platform not in DOMAIN_NATIVE_TEMPLATE_PROPERTIES:
        advanced_schema[
            _editable_optional(
                CONF_NATIVE_TEMPLATES_JSON,
                _yaml_text_editor_default(defaults.get(CONF_NATIVE_TEMPLATES_JSON)),
            )
        ] = YAML_TEXT_SELECTOR
    schema = {
        vol.Required(
            CONF_DEVICE_NAME, default=defaults.get(CONF_DEVICE_NAME, "Virtual Device")
        ): str,
        vol.Optional(CONF_DEVICE_DETAILS, default=dict): section(
            device_details_schema,
            {"collapsed": not (
                _text_default(defaults.get(CONF_DEVICE_CONFIGURATION_URL)).strip()
                and configuration_url_or_none(defaults.get(CONF_DEVICE_CONFIGURATION_URL)) is None
            )},
        ),
        vol.Required(
            CONF_ENTITY_NAME, default=defaults.get(CONF_ENTITY_NAME, "Virtual Entity")
        ): str,
        vol.Optional(CONF_ICON, default=defaults.get(CONF_ICON) or _air_quality_default_icon(
            platform, defaults.get(CONF_ENTITY_NAME), defaults.get(ATTR_ENTITY_ID),
            defaults.get(CONF_CLASS),
        )): ICON_SELECTOR,
        _editable_optional(
            CONF_ICON_TEMPLATE,
            defaults.get(CONF_ICON_TEMPLATE, ""),
        ): TEMPLATE_SELECTOR,
        # The frontend omits cleared optional text fields. A non-empty schema
        # default would silently restore the previous ID during validation.
        vol.Optional(ATTR_ENTITY_ID, default=""): str,
        vol.Required(
            CONF_PLATFORM, default=defaults.get(CONF_PLATFORM, DEFAULT_ENTITY_DOMAIN)
        ): selector.SelectSelector(selector.SelectSelectorConfig(
            options=VIRTUAL_ENTITY_DOMAINS,
            translation_key="entity_type",
            mode=selector.SelectSelectorMode.DROPDOWN,
        )),
        vol.Required(
            CONF_INITIAL_VALUE,
            default=defaults.get(CONF_INITIAL_VALUE, DEFAULT_ENTITY_VALUE),
        ): str,
        vol.Optional(
            CONF_INITIAL_AVAILABILITY,
            default=defaults.get(CONF_INITIAL_AVAILABILITY, True),
        ): cv.boolean,
        vol.Optional(
            CONF_PERSISTENT, default=defaults.get(CONF_PERSISTENT, True)
        ): cv.boolean,
        vol.Optional(
            CONF_SOURCE_ENTITIES_TEXT,
            default=defaults.get(CONF_SOURCE_ENTITIES_TEXT, ""),
        ): MULTILINE_TEXT_SELECTOR,
        vol.Optional(
            CONF_PULL_INTERVAL, default=defaults.get(CONF_PULL_INTERVAL, 0)
        ): PULL_INTERVAL_SELECTOR,
        _editable_optional(
            CONF_VALUE_TEMPLATE, defaults.get(CONF_VALUE_TEMPLATE, "")
        ): TEMPLATE_SELECTOR,
        _editable_optional(
            CONF_AVAILABILITY_TEMPLATE,
            defaults.get(CONF_AVAILABILITY_TEMPLATE, ""),
        ): TEMPLATE_SELECTOR,
        vol.Optional(CONF_ADVANCED_SETTINGS, default=dict): section(
            vol.Schema(advanced_schema),
            {"collapsed": True},
        ),
    }
    domain_schema = {}
    if platform in ("sensor", "air_quality"):
        domain_schema[vol.Optional("configure_air_quality_sources", default=False)] = selector.BooleanSelector()
    if platform == "air_quality":
        domain_schema[vol.Optional("configure_air_quality_rules", default=False)] = selector.BooleanSelector()
        recipe = defaults.get(CONF_AIR_QUALITY_LOGIC, {})
        if isinstance(recipe, Mapping) and recipe.get("mode") == "automatic":
            domain_schema[vol.Optional("air_quality_per_source", default=recipe.get("per_source", False))] = selector.BooleanSelector()
    if platform == "device_tracker":
        domain_schema.update(
            {
                vol.Optional(
                    CONF_PRESENCE_CLASSIFICATION,
                    default=defaults.get(CONF_PRESENCE_CLASSIFICATION, False),
                ): cv.boolean,
                _editable_optional(
                    CONF_POLYGON_GEOJSON_JSON,
                    _yaml_text_editor_default(defaults.get(CONF_POLYGON_GEOJSON_JSON)),
                ): YAML_TEXT_SELECTOR,
                vol.Optional(
                    CONF_POLYGON_FILES_TEXT,
                    default=defaults.get(CONF_POLYGON_FILES_TEXT, ""),
                ): MULTILINE_TEXT_SELECTOR,
                vol.Optional(CONF_POLYGON_CATALOG_IDS, default=defaults.get(CONF_POLYGON_CATALOG_IDS, [])): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=catalog_choices(hass, defaults.get(CONF_POLYGON_CATALOG_IDS, [])), multiple=True, mode="dropdown")
                ),
                vol.Optional(
                    CONF_POLYGON_STRATEGY_INPUT,
                    default=defaults.get(CONF_POLYGON_STRATEGY_INPUT, "majority"),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["adaptive", "majority", "priority", "latest", "median"],
                        translation_key="polygon_strategy",
                    )
                ),
                vol.Optional(
                    CONF_POLYGON_DISTANCE_INPUT,
                    default=defaults.get(CONF_POLYGON_DISTANCE_INPUT, 300),
                ): POLYGON_DISTANCE_SELECTOR,
                _editable_optional(
                    CONF_POLYGON_TRACKER_RULES_JSON,
                    _yaml_text_editor_default(
                        defaults.get(CONF_POLYGON_TRACKER_RULES_JSON)
                    ),
                ): YAML_TEXT_SELECTOR,
                _editable_optional(
                    CONF_POLYGON_ESPRESENSE_ANCHORS_JSON,
                    _yaml_text_editor_default(
                        defaults.get(CONF_POLYGON_ESPRESENSE_ANCHORS_JSON)
                    ),
                ): YAML_TEXT_SELECTOR,
                vol.Optional(
                    CONF_POLYGON_AWAY_STATE_INPUT,
                    default=defaults.get(CONF_POLYGON_AWAY_STATE_INPUT, "not_home"),
                ): str,
            }
        )
        person_default = defaults.get(CONF_POLYGON_PERSON, "")
        person_marker = (
            vol.Optional(CONF_POLYGON_PERSON, default=person_default)
            if person_default
            else vol.Optional(CONF_POLYGON_PERSON)
        )
        domain_schema[person_marker] = selector.EntitySelector(
            selector.EntitySelectorConfig(domain="person"),
        )
    elif platform == "light":
        domain_schema[
            vol.Required(
                CONF_MATTER_LIGHT_TYPE,
                default=defaults.get(CONF_MATTER_LIGHT_TYPE, "dimmable"),
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(MATTER_LIGHT_TYPES),
                translation_key="matter_light_type",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
        domain_schema.update(
            {
                vol.Optional(
                    CONF_LIGHT_RESPONSE_DELAY,
                    default=defaults.get(CONF_LIGHT_RESPONSE_DELAY, 2),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=30)),
                vol.Optional(
                    CONF_LIGHT_RESPONSE_RETRIES,
                    default=defaults.get(CONF_LIGHT_RESPONSE_RETRIES, 2),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=10)),
                vol.Optional(
                    CONF_LIGHT_IGNORE_UNRESPONSIVE,
                    default=defaults.get(CONF_LIGHT_IGNORE_UNRESPONSIVE, True),
                ): cv.boolean,
                vol.Optional(
                    CONF_LIGHT_STATE_MODE,
                    default=defaults.get(CONF_LIGHT_STATE_MODE, "observed"),
                ): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=["observed", "bounded_optimistic"],
                    translation_key="light_state_mode", mode="dropdown",
                )),
                **{
                    vol.Optional(key, default=defaults.get(key, default)):
                        selector.NumberSelector(selector.NumberSelectorConfig(
                            min=0 if key == CONF_LIGHT_OPTIMISTIC_WINDOW else 0.05,
                            max=5 if key == CONF_LIGHT_OPTIMISTIC_WINDOW else 300,
                            step=0.05, mode="box", unit_of_measurement="s",
                        ))
                    for key, default in LIGHT_COMMAND_OPTIONS.items()
                    if key != CONF_LIGHT_STATE_MODE
                },
            }
        )
    elif platform == "climate":
        domain_schema[vol.Optional(bc.ENABLED, default=defaults.get(bc.ENABLED, False))] = selector.BooleanSelector()
        domain_schema.update(_floor_feedback_schema(defaults))
        domain_schema[vol.Optional(bc.FORMULA, default=defaults.get(bc.FORMULA, bc.DEFAULT_FORMULA))] = TEMPLATE_SELECTOR
        room_sensors = _stored_entity_ids(
            defaults.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
        )
        room_sensor_marker = (
            vol.Optional(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID, default=room_sensors)
            if room_sensors
            else vol.Optional(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
        )
        domain_schema[room_sensor_marker] = selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", multiple=True, reorder=True),
        )
        domain_schema.update(_setpoint_compensation_schema(defaults))
    elif platform == "media_player":
        domain_schema[vol.Optional(
            CONF_MATTERBRIDGE_CONTROLS_ENABLED,
            default=defaults.get(CONF_MATTERBRIDGE_CONTROLS_ENABLED, False),
        )] = selector.BooleanSelector()
        domain_schema[vol.Optional(
            CONF_MATTERBRIDGE_CONTROL_LABEL,
            default=defaults.get(CONF_MATTERBRIDGE_CONTROL_LABEL, DEFAULT_CONTROL_LABEL),
        )] = selector.TextSelector()
        source_entities = [
            entity_id
            for entity_id in _stored_entity_ids(
                defaults.get(CONF_SOURCE_ENTITIES_TEXT, "")
            )
            if entity_id.startswith("media_player.")
        ]
        domain_schema[
            vol.Optional(
                CONF_MEDIA_PLAYER_SOURCE_PRIORITY,
                default=_media_player_common_priority(defaults),
            )
        ] = selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="media_player",
                include_entities=source_entities,
                multiple=True,
                reorder=True,
            )
        )
    elif platform == "camera":
        patrol_target = defaults.get(CONF_ONVIF_PATROL_TARGET)
        sources = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))
        has_frigate_source = hass is not None and any(
            source.startswith("camera.")
            and (registered := er.async_get(hass).async_get(source)) is not None
            and registered.platform == "frigate"
            for source in sources
        )
        if has_frigate_source or defaults.get(CONF_FRIGATE_MODE_SELECT):
            domain_schema[vol.Optional(CONF_FRIGATE_MODE_SELECT, default=defaults.get(CONF_FRIGATE_MODE_SELECT, False))] = selector.BooleanSelector()
        domain_schema[vol.Optional("patrol_auto_cycle", default=defaults.get("patrol_auto_cycle", False))] = selector.BooleanSelector()
        for field, default, minimum, maximum in (
            ("patrol_on_seconds", 300, 5, 86400),
            ("patrol_off_seconds", 1800, 5, 86400),
            ("patrol_settle_seconds", 5, 1, 120),
        ):
            domain_schema[vol.Optional(field, default=defaults.get(field, default))] = selector.NumberSelector(
                selector.NumberSelectorConfig(min=minimum, max=maximum, step=1, mode=selector.NumberSelectorMode.BOX)
            )
        domain_schema[vol.Optional("patrol_recording_scope", default=defaults.get("patrol_recording_scope", "patrol"))] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=["patrol", "movement"], translation_key="patrol_recording_scope")
        )
        recording_switch = defaults.get(CONF_FRIGATE_RECORDING_SWITCH)
        domain_schema[vol.Optional(CONF_FRIGATE_RECORDING_SWITCH, **(
            {"default": recording_switch} if recording_switch else {}
        ))] = selector.EntitySelector(selector.EntitySelectorConfig(domain="switch", integration="frigate"))
        domain_schema[vol.Optional(CONF_FRIGATE_MQTT_RECORDINGS_TOPIC, default=defaults.get(CONF_FRIGATE_MQTT_RECORDINGS_TOPIC, ""))] = selector.TextSelector()
        domain_schema[vol.Optional(CONF_FRIGATE_RECORDING_DURING_PATROL, default=defaults.get(CONF_FRIGATE_RECORDING_DURING_PATROL, "off"))] = selector.SelectSelector(selector.SelectSelectorConfig(options=["keep", "on", "off"], translation_key="frigate_patrol_state"))
        domain_schema[vol.Optional(CONF_FRIGATE_MOTION_DURING_PATROL, default=defaults.get(CONF_FRIGATE_MOTION_DURING_PATROL, defaults.get(CONF_FRIGATE_RECORDING_DURING_PATROL, "off")))] = selector.SelectSelector(selector.SelectSelectorConfig(options=["keep", "on", "off"], translation_key="frigate_patrol_state"))
        patrol_target_marker = (
            vol.Optional(CONF_ONVIF_PATROL_TARGET, default=patrol_target)
            if patrol_target
            else vol.Optional(CONF_ONVIF_PATROL_TARGET)
        )
        domain_schema.update({
            vol.Optional(CONF_ONVIF_PATROL_ENABLED, default=defaults.get(CONF_ONVIF_PATROL_ENABLED, False)): selector.BooleanSelector(),
            patrol_target_marker: selector.EntitySelector(selector.EntitySelectorConfig(domain="camera")),
            vol.Optional(CONF_ONVIF_PATROL_MODE, default=defaults.get(CONF_ONVIF_PATROL_MODE, "horizontal")): selector.SelectSelector(selector.SelectSelectorConfig(options=["horizontal", "vertical", "grid"], translation_key="onvif_patrol_mode")),
            vol.Optional(CONF_ONVIF_PATROL_INTERVAL, default=defaults.get(CONF_ONVIF_PATROL_INTERVAL, 30)): selector.NumberSelector(selector.NumberSelectorConfig(min=5, max=3600, step=1, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional(CONF_ONVIF_PATROL_SPEED, default=defaults.get(CONF_ONVIF_PATROL_SPEED, 0.5)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional(CONF_ONVIF_PATROL_PAN_MIN, default=defaults.get(CONF_ONVIF_PATROL_PAN_MIN, 0.1)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional(CONF_ONVIF_PATROL_PAN_MAX, default=defaults.get(CONF_ONVIF_PATROL_PAN_MAX, 0.1)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional(CONF_ONVIF_PATROL_TILT_MIN, default=defaults.get(CONF_ONVIF_PATROL_TILT_MIN, 0.1)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional(CONF_ONVIF_PATROL_TILT_MAX, default=defaults.get(CONF_ONVIF_PATROL_TILT_MAX, 0.1)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.BOX)),
        })
    elif platform == "alarm_control_panel":
        # Masked; reopening keeps the stored code, clearing the field removes it.
        domain_schema[vol.Optional(
            CONF_ALARM_CODE,
            description={"suggested_value": defaults.get(CONF_ALARM_CODE) or ""},
        )] = selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
    if platform == "sensor":
        units = sorted({aq_options.normalize_unit(str(unit))
                        for values in DEVICE_CLASS_UNITS.values() for unit in values
                        if unit} | {"mg/L", "NTU"})
        domain_schema[vol.Optional("sensor_unit", default=defaults.get("sensor_unit", "template"))] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=["template", *units],
                translation_key="sensor_unit", mode=selector.SelectSelectorMode.DROPDOWN)
        )
        domain_schema[vol.Optional("utility_meter_enabled", default=defaults.get("utility_meter_enabled", False))] = selector.BooleanSelector()
    if platform == "device_tracker":
        person = defaults.get(CONF_DAWARICH_PERSON_INPUT, "")
        selected_person = person if isinstance(person, list) else ([person] if person else [])
        dawarich_schema = {
            vol.Optional(CONF_DAWARICH_ENABLED_INPUT, default=defaults.get(
                CONF_DAWARICH_ENABLED_INPUT, bool(defaults.get(CONF_DAWARICH_URL_INPUT))
            )): selector.BooleanSelector(),
            vol.Optional(CONF_DAWARICH_URL_INPUT, default=defaults.get(CONF_DAWARICH_URL_INPUT, "")): selector.TextSelector(),
            vol.Optional(CONF_DAWARICH_API_KEY_INPUT, default=defaults.get(CONF_DAWARICH_API_KEY_INPUT, "")): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_DAWARICH_AUTH_MODE_INPUT, default=defaults.get(CONF_DAWARICH_AUTH_MODE_INPUT, "bearer")): selector.SelectSelector(
                selector.SelectSelectorConfig(options=["bearer", "query"], translation_key="dawarich_auth_mode")
            ),
            vol.Optional(CONF_DAWARICH_POLL_INTERVAL_INPUT, default=defaults.get(CONF_DAWARICH_POLL_INTERVAL_INPUT, 60)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=15, max=3600, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_HISTORY_LIMIT_INPUT, default=defaults.get(CONF_DAWARICH_HISTORY_LIMIT_INPUT, 10)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=100, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_MAX_AGE_SECONDS_INPUT, default=defaults.get(CONF_DAWARICH_MAX_AGE_SECONDS_INPUT, 86400)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=60, max=86400, step=60, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_MAX_ACCURACY_INPUT, default=defaults.get(CONF_DAWARICH_MAX_ACCURACY_INPUT, 200)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=10000, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_INCLUDE_VISITS_INPUT, default=defaults.get(CONF_DAWARICH_INCLUDE_VISITS_INPUT, True)): selector.BooleanSelector(),
            vol.Optional(CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT, default=defaults.get(CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT, 30)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=365, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_VERIFY_SSL_INPUT, default=defaults.get(CONF_DAWARICH_VERIFY_SSL_INPUT, False)): selector.BooleanSelector(),
            vol.Optional(CONF_DAWARICH_REQUEST_TIMEOUT_INPUT, default=defaults.get(CONF_DAWARICH_REQUEST_TIMEOUT_INPUT, 15)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=5, max=60, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_DAWARICH_MEMBER_INPUT, default=defaults.get(CONF_DAWARICH_MEMBER_INPUT, "")): selector.TextSelector(),
            vol.Optional(CONF_DAWARICH_PERSON_INPUT, default=selected_person): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="person", multiple=True)
            ),
            vol.Optional(CONF_DAWARICH_TEST_INPUT, default=defaults.get(CONF_DAWARICH_TEST_INPUT, False)): selector.BooleanSelector(),
        }
        if include_tracking:
            schema[vol.Optional(CONF_DAWARICH_SETTINGS, default=dict)] = section(
                vol.Schema(dawarich_schema), {"collapsed": not defaults.get(CONF_DAWARICH_ENABLED_INPUT, False)},
            )
    if platform == "device_tracker":
        presence_schema = {
            vol.Optional(CONF_PRESENCE_ENABLED_INPUT, default=defaults.get(CONF_PRESENCE_ENABLED_INPUT, False)): selector.BooleanSelector(),
            vol.Optional("presence_wifi_entities", default=defaults.get("presence_wifi_entities", [])): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["device_tracker", "binary_sensor", "sensor"], multiple=True)
            ),
        }
        for key in ("wifi_ssids", "ble_addresses", "ble_sources"):
            presence_schema[vol.Optional("presence_" + key, default=defaults.get("presence_" + key, "ab_gateway" if key == "ble_sources" else ""))] = MULTILINE_TEXT_SELECTOR
        for key, minimum, maximum in (("ble_timeout", 10, 3600), ("ble_min_rssi", -127, 0)):
            presence_schema[vol.Optional("presence_" + key, default=defaults.get("presence_" + key, LOCAL_PRESENCE_DEFAULTS[key]))] = selector.NumberSelector(
                selector.NumberSelectorConfig(min=minimum, max=maximum, step=1, mode=selector.NumberSelectorMode.BOX)
            )
        if include_tracking:
            schema[vol.Optional(CONF_LOCAL_PRESENCE_SETTINGS, default=dict)] = section(
                vol.Schema(presence_schema), {"collapsed": not defaults.get(CONF_PRESENCE_ENABLED_INPUT, False)}
            )
    if domain_schema:
        schema[vol.Optional(CONF_DOMAIN_SETTINGS, default=dict)] = section(
            vol.Schema(domain_schema),
            {"collapsed": platform not in {"climate", "light", "media_player"} and not defaults.get("utility_meter_enabled", False)},
        )
    native_template_properties = DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ())
    if native_template_properties:
        template_defaults = _native_template_defaults(platform, defaults)
        template_schema = {}
        for property_name in native_template_properties:
            default = template_defaults.get(property_name)
            marker = _editable_optional(
                property_name,
                default if isinstance(default, str) else "",
            )
            template_schema[marker] = _native_property_selector(platform, property_name)
        schema[vol.Optional(CONF_NATIVE_VALUE_TEMPLATES, default=dict)] = section(
            vol.Schema(template_schema),
            # A camera's H.264/RTSP URL is its stream_source native value.
            # Keep this section open for cameras so users can configure a
            # direct H.264 source without having to discover an advanced,
            # generic-looking template group.
            {
                "collapsed": platform
                not in {
                    "binary_sensor",
                    "camera",
                    "number",
                    "sensor",
                }
            },
        )
    completed_schema = _complete_form_schema(vol.Schema(schema, extra=vol.ALLOW_EXTRA))
    for marker in completed_schema.schema:
        if marker == ATTR_ENTITY_ID:
            marker.description = {"suggested_value": default_entity_id}
            break
    return completed_schema


def _needs_domain_specific_form(user_input) -> bool:
    """Return true when a newly selected domain needs its dedicated fields."""
    platform = user_input.get(CONF_PLATFORM)
    native_template_properties = DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform)
    submitted_native_templates = user_input.get(CONF_NATIVE_VALUE_TEMPLATES)
    if native_template_properties and (
        not isinstance(submitted_native_templates, Mapping)
        or set(submitted_native_templates) != set(native_template_properties)
    ):
        return True
    if platform == "device_tracker":
        return (
            CONF_POLYGON_STRATEGY_INPUT not in user_input
            or CONF_DAWARICH_AUTH_MODE_INPUT not in user_input
        )
    if platform == "light":
        return CONF_MATTER_LIGHT_TYPE not in user_input
    return False


def _with_hidden_native_template_defaults(
    user_input: dict[str, Any],
    defaults: Mapping | None,
) -> dict[str, Any]:
    """Preserve nonstandard native templates hidden by a dedicated domain form."""
    if (
        user_input.get(CONF_PLATFORM) not in DOMAIN_NATIVE_TEMPLATE_PROPERTIES
        or CONF_NATIVE_TEMPLATES_JSON in user_input
        or not isinstance(defaults, Mapping)
    ):
        return user_input

    hidden_templates = defaults.get(CONF_NATIVE_TEMPLATES_JSON)
    if not hidden_templates:
        return user_input
    return {
        **user_input,
        CONF_NATIVE_TEMPLATES_JSON: hidden_templates,
    }


def _merge_entity_form_defaults(
    user_input: dict[str, Any],
    defaults: Mapping | None,
) -> dict[str, Any]:
    """Keep collapsed form sections while applying submitted edits."""
    if not isinstance(defaults, Mapping):
        return user_input
    merged = _flatten_entity_form_sections(defaults)
    # This top-level field is always visible; omission means it was cleared,
    # unlike omitted values inside collapsed sections.
    merged[ATTR_ENTITY_ID] = ""
    for field, value in user_input.items():
        if field == CONF_NATIVE_VALUE_TEMPLATES and isinstance(value, Mapping):
            previous = merged.get(field)
            if isinstance(previous, Mapping):
                merged[field] = {**previous, **value}
                continue
        merged[field] = value
    return merged


def _complete_domain_form_defaults(user_input: dict[str, Any]) -> dict[str, Any]:
    """Fill the selected domain's dynamic controls before reopening its form."""
    completed = dict(user_input)
    platform = completed.get(CONF_PLATFORM)
    if platform in DOMAIN_NATIVE_TEMPLATE_PROPERTIES:
        completed[CONF_NATIVE_VALUE_TEMPLATES] = _native_template_defaults(
            platform,
            completed,
        )
    if platform == "device_tracker":
        completed.setdefault(CONF_POLYGON_STRATEGY_INPUT, "majority")
    return completed


def _align_form_entity_id_domain(user_input: dict[str, Any]) -> dict[str, Any]:
    """Keep a UI entity ID's object ID while aligning its selected domain."""
    platform = user_input.get(CONF_PLATFORM)
    entity_id = user_input.get(ATTR_ENTITY_ID)
    if platform not in VIRTUAL_ENTITY_DOMAINS or not isinstance(entity_id, str):
        return user_input
    current_domain, separator, object_id = entity_id.strip().partition(".")
    if (
        not separator
        or not object_id
        or current_domain == platform
        or current_domain not in VIRTUAL_ENTITY_DOMAINS
    ):
        return user_input
    updated_input = dict(user_input)
    updated_input[ATTR_ENTITY_ID] = f"{platform}.{object_id}"
    return updated_input


def _device_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the Device-only metadata form used by the options flow."""
    defaults = defaults or {}
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_DEVICE_NAME,
                    default=defaults.get(CONF_DEVICE_NAME, "Virtual Device"),
                ): str,
                vol.Optional(
                    CONF_DEVICE_ID, default=defaults.get(CONF_DEVICE_ID, "")
                ): str,
                vol.Optional(
                    CONF_DEVICE_MANUFACTURER,
                    default=defaults.get(CONF_DEVICE_MANUFACTURER, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_MODEL, default=defaults.get(CONF_DEVICE_MODEL, "")
                ): str,
                vol.Optional(
                    CONF_DEVICE_SW_VERSION,
                    default=defaults.get(CONF_DEVICE_SW_VERSION, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_HW_VERSION,
                    default=defaults.get(CONF_DEVICE_HW_VERSION, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_SERIAL_NUMBER,
                    default=defaults.get(CONF_DEVICE_SERIAL_NUMBER, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_CONFIGURATION_URL,
                    default=defaults.get(CONF_DEVICE_CONFIGURATION_URL, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_SUGGESTED_AREA,
                    default=defaults.get(CONF_DEVICE_SUGGESTED_AREA, ""),
                ): str,
                vol.Optional(
                    CONF_DEVICE_VIA_DEVICE_ID,
                    default=defaults.get(CONF_DEVICE_VIA_DEVICE_ID, ""),
                ): selector.DeviceSelector(),
            }
        )
    )


_ENTITY_ID_ABBREVIATIONS = {
    "living_room": "room_lv",
    "dressing_room": "room_dr",
    "bathroom": "room_bt",
    "bedroom": "room_bed",
    "kitchen": "room_k",
    "laundry_room": "room_ld",
    "entrance": "room_e",
    "doorstep": "area_d",
    "server_room": "room_s",
    "hallway": "area_h",
    "camera": "cctv",
    "cctv": "cctv",
    "robot_vacuum": "rvcu",
    "carbon_dioxide": "co2",
    "carbon_monoxide": "co",
    "formaldehyde": "h2ho",
    "particulate_matter": "pm",
    "radon": "radon",
    "smoke": "smoke",
    "volatile_organic_compound": "voc",
    "illumination": "ill",
    "humidity": "humi",
    "temperature": "temp",
    "vibration": "vib",
    "air_conditioner": "airc",
    "heating_and_air_conditioning_system": "hvac",
    "lightling_controller": "light",
    "lighting_controller": "light",
    "presence": "pres",
    "indirect": "ind",
    "bulb": "bb",
    "ceiling_light": "clight",
    "powder": "pd",
    "focused_light": "fclight",
    # Rooms and areas: keep the room_/area_ convention of the original names.
    "dining_room": "room_dn",
    "master_bedroom": "room_mbed",
    "primary_bedroom": "room_mbed",
    "guest_bedroom": "room_gbed",
    "guest_room": "room_gst",
    "kids_room": "room_kid",
    "children_room": "room_kid",
    "study_room": "room_st",
    "home_office": "room_off",
    "utility_room": "room_ut",
    "storage_room": "room_str",
    "powder_room": "room_pd",
    "walk_in_closet": "room_wc",
    "balcony": "area_bal",
    "terrace": "area_ter",
    "garage": "area_grg",
    "garden": "area_gdn",
    "backyard": "area_by",
    "front_yard": "area_fy",
    "driveway": "area_dw",
    "staircase": "area_stair",
    "basement": "area_bsmt",
    "attic": "area_att",
    # Lighting: match full fixture names before their component words.
    "ceiling_lamp": "clight",
    "light_bulb": "bb",
    "wall_light": "wlight",
    "wall_lamp": "wlight",
    "floor_lamp": "flamp",
    "table_lamp": "tlamp",
    "desk_lamp": "dlamp",
    "pendant_light": "plight",
    "spotlight": "spot",
    "downlight": "dlight",
    "track_light": "tlight",
    "strip_light": "strip",
    "led_strip": "strip",
    "night_light": "nlight",
    "under_cabinet_light": "uclight",
    "color_temperature": "ctemp",
    "colour_temperature": "ctemp",
    "brightness": "bri",
    # Appliances, climate, and water equipment.
    "robot_vacuum_cleaner": "rvcu",
    "vacuum_cleaner": "vcu",
    "washing_machine": "wm",
    "tumble_dryer": "tdry",
    "dishwasher": "dwash",
    "refrigerator": "frdg",
    "fridge": "frdg",
    "freezer": "frzr",
    "microwave_oven": "mw",
    "microwave": "mw",
    "range_hood": "rhood",
    "coffee_machine": "coffee",
    "air_purifier": "apur",
    "humidifier": "hmdf",
    "dehumidifier": "dhmdf",
    "ceiling_fan": "cfan",
    "exhaust_fan": "efan",
    "ventilation": "vent",
    "heat_pump": "hpump",
    "water_heater": "whtr",
    "floor_heating": "fheat",
    "thermostat": "tstat",
    "water_purifier": "wpur",
    "water_pump": "wpump",
    "circulation_pump": "cpump",
    "irrigation": "irrig",
    # Measurements and equipment status; leave generic sensor/switch names alone.
    "relative_humidity": "rhumi",
    "absolute_humidity": "ahumi",
    "dew_point": "dew",
    "air_pressure": "apres",
    "atmospheric_pressure": "apres",
    "water_pressure": "wpres",
    "air_quality": "aq",
    "air_quality_index": "aqi",
    "total_volatile_organic_compounds": "tvoc",
    "total_volatile_organic_compound": "tvoc",
    "volatile_organic_compounds": "voc",
    "illuminance": "ill",
    "occupancy": "occ",
    "water_leak": "wleak",
    "battery_level": "batt_lvl",
    "battery_low": "batt_low",
    "battery": "batt",
    "signal_strength": "sig",
    "link_quality": "lqi",
    "power_consumption": "pwr",
    "energy_consumption": "energy",
    "electric_current": "amps",
    "voltage": "volt",
    "frequency": "freq",
    "power_factor": "pf",
    "water_flow": "wflow",
    "water_consumption": "wuse",
    "gas_consumption": "guse",
    "wind_speed": "wspd",
    "wind_direction": "wdir",
    "rainfall": "rain",
    "soil_moisture": "soil_moist",
    "ultraviolet_index": "uvi",
    "remaining_time": "remain",
    "elapsed_time": "elapsed",
    "filter_life": "flt_life",
    "filter_remaining": "flt_remain",
    # Access, media, and networking.
    "front_door": "fdoor",
    "back_door": "bdoor",
    "garage_door": "gdoor",
    "door_lock": "dlock",
    "doorbell": "dbell",
    "roller_shutter": "rshutter",
    "roller_blind": "rblind",
    "curtain": "curt",
    "smart_plug": "plug",
    "power_strip": "pstrip",
    "television": "tv",
    "media_player": "media",
    "remote_control": "remote",
    "access_point": "ap",
    "network_attached_storage": "nas",
    "uninterruptible_power_supply": "ups",
    "download_speed": "dl_spd",
    "upload_speed": "ul_spd",
}
_ENTITY_ID_ABBREVIATION_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(sorted(_ENTITY_ID_ABBREVIATIONS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)


def _abbreviated_entity_slug(name: str) -> str:
    """Shorten whole phrases once, preserving unrelated words and abbreviations."""
    return _ENTITY_ID_ABBREVIATION_PATTERN.sub(
        lambda match: _ENTITY_ID_ABBREVIATIONS[match.group()], slugify(name)
    )


def _default_virtual_entity_id(
    platform: str, entity_name: str, device_name: str | None = None
) -> str:
    """Generate an ID from the virtual entity name, independent of its Device."""
    if platform not in VIRTUAL_ENTITY_DOMAINS:
        return ""
    object_id = _abbreviated_entity_slug(str(entity_name).removeprefix("+"))
    if not object_id:
        return ""
    object_id = object_id[:MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH].rstrip("_")
    return f"{platform}.{object_id}"


def _default_virtual_entity_id_for_sources(
    platform: str,
    entity_name: str,
    source_entity_ids: Collection[str],
    device_name: str | None = None,
) -> str:
    """Generate a copy-safe default ID without changing the domain prefix."""
    entity_id = _default_virtual_entity_id(platform, entity_name, device_name)
    if entity_id not in source_entity_ids:
        return entity_id

    suffix = "_copy"
    object_id = entity_id.split(".", 1)[1]
    object_id = object_id[: MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH - len(suffix)]
    object_id = object_id.rstrip("_") + suffix
    return f"{platform}.{object_id}"


def _refresh_generated_entity_id(user_input: dict, defaults: Mapping | None) -> dict:
    """Follow a changed creation name only while the suggested ID is untouched."""
    defaults = _flatten_entity_form_sections(defaults)
    platform = user_input.get(CONF_PLATFORM, DEFAULT_ENTITY_DOMAIN)
    old_name = defaults.get(CONF_ENTITY_NAME, "")
    old_suggestion = _default_virtual_entity_id_for_sources(
        platform, old_name,
        _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)),
    )
    submitted_id = _text_default(user_input.get(ATTR_ENTITY_ID)).strip()
    if (defaults.get(ATTR_ENTITY_ID) in (None, "", old_suggestion)
            and user_input.get(CONF_ENTITY_NAME, "") != old_name
            and submitted_id == old_suggestion):
        return {**user_input, ATTR_ENTITY_ID: ""}
    return user_input


def _reject_json_constant(value: str):
    """Reject Python-only JSON constants such as NaN and Infinity."""
    raise ValueError(f"Invalid JSON constant: {value}")


def _unique_json_object(pairs):
    """Match the YAML editor's rejection of silently overwritten keys."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate configuration key")
        result[key] = value
    return result


def _parse_yaml_value(value: Any, field_name: str):
    """Parse a native YAML-editor value or legacy JSON/YAML text."""
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            try:
                value = json.loads(
                    value,
                    parse_constant=_reject_json_constant,
                    object_pairs_hook=_unique_json_object,
                )
            except json.JSONDecodeError:
                value = yaml.load(value, Loader=_StrictYamlLoader)
        except (RecursionError, TypeError, ValueError, yaml.YAMLError) as err:
            raise InvalidJson(field_name) from err
    return _validate_ha_json_value(value, field_name)


def _parse_json_object(value: Any, field_name: str) -> dict[str, Any]:
    """Parse an object from the YAML editor or a legacy JSON string."""
    if value in (None, ""):
        return {}
    parsed = _parse_yaml_value(value, field_name)
    if not isinstance(parsed, dict):
        raise InvalidJson(field_name)
    return parsed


def _parse_json_value(value: Any, field_name: str):
    """Parse any value from the YAML editor or a legacy JSON string."""
    return _parse_yaml_value(value, field_name)


def _validate_ha_json_value(value, field_name: str):
    """Reject JSON values that Home Assistant cannot persist."""
    active_containers = set()

    def validate_nested(item, depth=0):
        # HA's encoder accepts NaN/Infinity as null and coerces non-string
        # keys. Validate before encoding so saving cannot silently change
        # native YAML-editor payloads or JSON exponent-overflow values.
        if depth > 100:
            raise ValueError("Configuration nesting exceeds the editable limit")
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("Configuration numbers must be finite")
        if not isinstance(item, (Mapping, list, tuple, set, frozenset)):
            return
        identity = id(item)
        if identity in active_containers:
            raise ValueError("Recursive configuration is not supported")
        active_containers.add(identity)
        try:
            if isinstance(item, Mapping):
                if any(not isinstance(key, str) for key in item):
                    raise ValueError("Configuration keys must be strings")
                children = item.values()
            else:
                children = item
            for child in children:
                validate_nested(child, depth + 1)
        finally:
            active_containers.remove(identity)

    try:
        validate_nested(value)
        json_bytes(value)
    except (OverflowError, RecursionError, TypeError, ValueError) as err:
        raise InvalidJson(field_name) from err
    return value


def _parse_source_entities(value: Any) -> list[str]:
    """Normalize source IDs from current and legacy form payload shapes."""
    if value is None:
        return []
    if isinstance(value, str):
        if not value:
            return []
        raw_entities = value.replace(",", "\n").splitlines()
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_entities = list(value)
        if isinstance(value, (set, frozenset)):
            raw_entities.sort(key=lambda item: str(item))
    else:
        raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)

    normalized_entities = []
    for entity_id in raw_entities:
        if not isinstance(entity_id, str):
            raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)
        entity_id = entity_id.strip()
        if entity_id:
            normalized_entities.append(entity_id)
    try:
        source_entities = [cv.entity_id(entity_id) for entity_id in normalized_entities]
    except vol.Invalid as err:
        raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT) from err
    return list(dict.fromkeys(source_entities))


def _parse_attribute_sources(value: str) -> dict[str, dict[str, str]]:
    parsed = _parse_json_object(value, CONF_ATTRIBUTE_SOURCES_JSON)
    attribute_sources = {}
    for target_attribute, source in parsed.items():
        if (
            not isinstance(target_attribute, str)
            or not target_attribute.strip()
            or target_attribute.strip() in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
        ):
            raise InvalidJson(CONF_ATTRIBUTE_SOURCES_JSON)

        normalized_name = target_attribute.strip()
        if normalized_name in attribute_sources:
            raise InvalidJson(CONF_ATTRIBUTE_SOURCES_JSON)
        attribute_sources[normalized_name] = _parse_source_reference(
            source,
            CONF_ATTRIBUTE_SOURCES_JSON,
        )
    return attribute_sources


def _parse_template_sources(value: str) -> dict[str, dict[str, str]]:
    parsed = _parse_json_object(value, CONF_TEMPLATE_SOURCES_JSON)
    template_sources = {}
    for variable_name, source in parsed.items():
        if (
            not isinstance(variable_name, str)
            or not TEMPLATE_VARIABLE_NAME.fullmatch(variable_name.strip())
            or variable_name.strip().casefold() in JINJA_RESERVED_VARIABLE_NAMES
        ):
            raise InvalidJson(CONF_TEMPLATE_SOURCES_JSON)
        normalized_name = variable_name.strip()
        if normalized_name in template_sources:
            raise InvalidJson(CONF_TEMPLATE_SOURCES_JSON)
        template_sources[normalized_name] = _parse_source_reference(
            source,
            CONF_TEMPLATE_SOURCES_JSON,
            default_attribute="state",
        )
    return template_sources


def _parse_domain_options(value: str) -> dict[str, Any]:
    domain_options = _parse_json_object(value, CONF_DOMAIN_OPTIONS_JSON)
    if any(key in _DOMAIN_OPTION_RESERVED_KEYS for key in domain_options):
        raise InvalidJson(CONF_DOMAIN_OPTIONS_JSON)
    return domain_options


def _parse_native_templates(value: str) -> dict[str, str]:
    """Parse templates which feed native Home Assistant properties."""
    parsed = _parse_json_object(value, CONF_NATIVE_TEMPLATES_JSON)
    templates = {}
    for name, template in parsed.items():
        if (
            not VirtualEntity._valid_native_template_name(name)
            or not isinstance(template, str)
            or not template.strip()
        ):
            raise InvalidJson(CONF_NATIVE_TEMPLATES_JSON)
        normalized_name = name.strip()
        if normalized_name in templates:
            raise InvalidJson(CONF_NATIVE_TEMPLATES_JSON)
        templates[normalized_name] = repair_legacy_enum_template(template)
    return templates


def _normalize_attribute_mapping(
    value: Mapping,
    field_name: str,
    *,
    templates: bool = False,
) -> dict[str, Any]:
    """Normalize attribute names without silently merging distinct inputs."""
    normalized = {}
    for name, item in value.items():
        if (
            not isinstance(name, str)
            or not name.strip()
            or name.strip() in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
            or templates
            and (not isinstance(item, str) or not item.strip())
        ):
            raise InvalidJson(field_name)
        normalized_name = name.strip()
        if normalized_name in normalized:
            raise InvalidJson(field_name)
        normalized[normalized_name] = (
            repair_legacy_enum_template(item) if templates else item
        )
    return normalized


def _without_transient_source_attributes(value: Mapping) -> dict[str, Any]:
    """Drop Home Assistant-owned source metadata from editable attributes."""
    return {
        name: item
        for name, item in value.items()
        if name not in TRANSIENT_SOURCE_ATTRIBUTE_NAMES
    }


def _parse_command_actions(value: str, platform: str | None = None) -> dict[str, Any]:
    """Parse and validate command-to-HA-action mappings."""
    parsed = repair_legacy_template_data(
        _parse_json_object(value, CONF_COMMAND_ACTIONS_JSON)
    )
    valid_commands = _platform_command_names(platform) if platform else None
    normalized_actions = {}
    for command, spec in parsed.items():
        if not isinstance(command, str) or not command.strip().isidentifier():
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        normalized_command = command.strip()
        if normalized_command in normalized_actions:
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        if valid_commands is not None and normalized_command not in valid_commands:
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        if isinstance(spec, list):
            sequence = spec
        elif isinstance(spec, dict) and "sequence" in spec:
            if set(spec) - {"sequence", "optimistic"}:
                raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
            sequence = spec.get("sequence")
            if not isinstance(spec.get("optimistic", True), bool):
                raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        elif isinstance(spec, dict):
            sequence = [spec]
        else:
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        if not isinstance(sequence, list) or not sequence:
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON)
        try:
            cv.SCRIPT_SCHEMA(sequence)
        except vol.Invalid as err:
            raise InvalidJson(CONF_COMMAND_ACTIONS_JSON) from err
        normalized_actions[normalized_command] = spec
    return normalized_actions


def _parse_event_hooks(value: str) -> list[dict[str, Any]]:
    parsed = _parse_json_value(value, CONF_EVENT_HOOKS_JSON)
    if parsed in (None, ""):
        return []

    if isinstance(parsed, dict):
        parsed = [
            {**hook, "name": name}
            if isinstance(hook, dict) and "name" not in hook
            else hook
            for name, hook in parsed.items()
        ]
    if not isinstance(parsed, list):
        raise InvalidJson(CONF_EVENT_HOOKS_JSON)

    hooks = []
    for hook in parsed:
        if not isinstance(hook, dict):
            raise InvalidJson(CONF_EVENT_HOOKS_JSON)
        next_hook = repair_legacy_template_data(_plain_options(hook))
        trigger = str(next_hook.get("trigger", "state")).strip().lower()
        if trigger not in {"state", "event"}:
            raise InvalidJson(CONF_EVENT_HOOKS_JSON)
        next_hook["trigger"] = trigger

        if trigger == "state":
            entity_ids = next_hook.get(ATTR_ENTITY_ID, next_hook.get("entity_ids"))
            if isinstance(entity_ids, str):
                entity_ids = [entity_ids]
            if not isinstance(entity_ids, list) or not entity_ids:
                raise InvalidEntityReference(CONF_EVENT_HOOKS_JSON)
            try:
                entity_ids = list(
                    dict.fromkeys(
                        cv.entity_id(str(entity_id).strip()) for entity_id in entity_ids
                    )
                )
            except vol.Invalid as err:
                raise InvalidEntityReference(CONF_EVENT_HOOKS_JSON) from err
            next_hook[ATTR_ENTITY_ID] = entity_ids
            next_hook.pop("entity_ids", None)

            attributes = next_hook.get(
                CONF_ATTRIBUTE, next_hook.get("attributes_changed")
            )
            if isinstance(attributes, str):
                next_hook[CONF_ATTRIBUTE] = [attributes]
            elif attributes is not None:
                if not isinstance(attributes, list) or any(
                    not isinstance(attribute, str) for attribute in attributes
                ):
                    raise InvalidJson(CONF_EVENT_HOOKS_JSON)
                next_hook[CONF_ATTRIBUTE] = attributes
            next_hook.pop("attributes_changed", None)
        else:
            event_type = str(next_hook.get("event_type", "")).strip()
            if not event_type:
                raise InvalidJson(CONF_EVENT_HOOKS_JSON)
            next_hook["event_type"] = event_type
            if "event_data" in next_hook and not isinstance(
                next_hook["event_data"], dict
            ):
                raise InvalidJson(CONF_EVENT_HOOKS_JSON)

        for field_name in (CONF_ATTRIBUTES, CONF_ATTRIBUTE_TEMPLATES):
            if field_name in next_hook:
                field_value = next_hook[field_name]
                if not isinstance(field_value, dict):
                    raise InvalidJson(CONF_EVENT_HOOKS_JSON)
                next_hook[field_name] = _normalize_attribute_mapping(
                    field_value,
                    CONF_EVENT_HOOKS_JSON,
                    templates=field_name == CONF_ATTRIBUTE_TEMPLATES,
                )

        if "debounce" in next_hook:
            try:
                if isinstance(next_hook["debounce"], bool):
                    raise TypeError
                debounce = float(next_hook["debounce"])
            except (TypeError, ValueError, OverflowError) as err:
                raise InvalidJson(CONF_EVENT_HOOKS_JSON) from err
            if not math.isfinite(debounce):
                raise InvalidJson(CONF_EVENT_HOOKS_JSON)
            next_hook["debounce"] = max(0, debounce)
        for boolean_field in ("enabled", "refresh"):
            if boolean_field not in next_hook:
                continue
            try:
                next_hook[boolean_field] = cv.boolean(next_hook[boolean_field])
            except vol.Invalid as err:
                raise InvalidJson(CONF_EVENT_HOOKS_JSON) from err

        hooks.append(next_hook)
    return hooks


def _platform_schema(platform: str):
    module = import_module(f".{platform}", __package__)
    return getattr(module, f"{platform.upper()}_SCHEMA", None) or module.ENTITY_SCHEMA


def _platform_validator(platform: str):
    """Load the platform schema and optional domain validator."""
    module = import_module(f".{platform}", __package__)
    schema = getattr(module, f"{platform.upper()}_SCHEMA", None) or module.ENTITY_SCHEMA
    return schema, getattr(module, "validate_domain_options", None)


def _validate_platform_entity(
    entity: dict[str, Any],
    schema=None,
    validate_domain_options=None,
) -> None:
    platform = entity[CONF_PLATFORM]
    schema_entity = dict(entity)
    schema_entity.pop(CONF_PLATFORM, None)
    try:
        if schema is None:
            schema = _platform_schema(platform)
            module = import_module(f".{platform}", __package__)
            validate_domain_options = getattr(module, "validate_domain_options", None)
        validated_entity = schema(schema_entity)
        if _contains_non_finite_number(validated_entity):
            raise ValueError("Domain options must contain only finite numbers")
        if validate_domain_options:
            validate_domain_options(validated_entity)
    except (
        AttributeError,
        ImportError,
        OverflowError,
        TypeError,
        ValueError,
        vol.Invalid,
    ) as err:
        _LOGGER.error(
            "Virtual Layer domain validation failed (platform=%s, error=%s)",
            platform,
            err,
            exc_info=True,
        )
        raise InvalidDomainOptions from err


def _contains_non_finite_number(value: Any) -> bool:
    """Return whether nested user input contains NaN or infinity."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, Mapping):
        return any(
            _contains_non_finite_number(key) or _contains_non_finite_number(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_contains_non_finite_number(item) for item in value)
    return False


def _parse_source_reference(
    source, field_name: str, default_attribute: str | None = None
) -> dict[str, str]:
    if isinstance(source, str):
        source = source.strip()
        if default_attribute is not None:
            try:
                return {
                    ATTR_ENTITY_ID: cv.entity_id(source),
                    CONF_ATTRIBUTE: default_attribute,
                }
            except vol.Invalid:
                if "." not in source:
                    raise InvalidEntityReference(field_name)
        entity_id, _, attribute = source.rpartition(".")
    elif isinstance(source, dict):
        entity_id = source.get(ATTR_ENTITY_ID, "")
        attribute = source.get(CONF_ATTRIBUTE, default_attribute or "")
    else:
        raise InvalidJson(field_name)

    entity_id = str(entity_id).strip()
    attribute = str(attribute).strip()
    if not entity_id or not attribute:
        raise InvalidJson(field_name)

    try:
        entity_id = cv.entity_id(entity_id)
    except vol.Invalid as err:
        raise InvalidEntityReference(field_name) from err

    return {
        ATTR_ENTITY_ID: entity_id,
        CONF_ATTRIBUTE: attribute,
    }


def _validate_entity_references(entity: dict[str, Any]) -> None:
    """Reject explicit source references back to the virtual entity itself."""
    entity_id = entity.get(ATTR_ENTITY_ID)
    if not entity_id:
        return
    if entity_id in entity.get(CONF_SOURCE_ENTITIES, []):
        raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)
    if entity_id in (entity.get(CONF_LOCAL_PRESENCE) or {}).get("wifi_entities", []):
        raise InvalidEntityReference("presence_wifi_entities")
    for field_name, sources in (
        (CONF_ATTRIBUTE_SOURCES_JSON, entity.get(CONF_ATTRIBUTE_SOURCES, {})),
        (CONF_TEMPLATE_SOURCES_JSON, entity.get(CONF_TEMPLATE_SOURCES, {})),
    ):
        if any(source.get(ATTR_ENTITY_ID) == entity_id for source in sources.values()):
            raise InvalidEntityReference(field_name)
    for hook in entity.get(CONF_EVENT_HOOKS, []):
        if not isinstance(hook, Mapping) or hook.get("trigger") != "state":
            continue
        entity_ids = hook.get(ATTR_ENTITY_ID, [])
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]
        if entity_id in entity_ids:
            raise InvalidEntityReference(CONF_EVENT_HOOKS_JSON)


def _virtual_entity_id(entity: Mapping) -> str | None:
    """Return the configured or deterministic entity id for a UI entity."""
    platform = entity.get(CONF_PLATFORM)
    if platform not in VIRTUAL_ENTITY_DOMAINS:
        return None

    entity_id = entity.get(ATTR_ENTITY_ID)
    if isinstance(entity_id, str) and entity_id:
        try:
            entity_id = cv.entity_id(entity_id)
        except vol.Invalid:
            return None
        return entity_id if entity_id.startswith(f"{platform}.") else None

    name = entity.get(CONF_NAME)
    if not isinstance(name, str) or not name:
        return None
    return _default_virtual_entity_id(platform, name)


def _entity_dependency_sources(entity: Mapping) -> dict[str, str]:
    """Return explicit source entities and the field that configured each one."""
    sources = {}
    presence = entity.get(CONF_LOCAL_PRESENCE)
    if isinstance(presence, Mapping) and isinstance(presence.get("wifi_entities"), list):
        for source in presence["wifi_entities"]:
            if isinstance(source, str):
                sources[source] = "presence_wifi_entities"
    source_entities = entity.get(CONF_SOURCE_ENTITIES, [])
    if isinstance(source_entities, (list, tuple, set)):
        for entity_id in source_entities:
            if isinstance(entity_id, str):
                sources[entity_id] = CONF_SOURCE_ENTITIES_TEXT

    for field_name, source_group in (
        (CONF_ATTRIBUTE_SOURCES_JSON, entity.get(CONF_ATTRIBUTE_SOURCES, {})),
        (CONF_TEMPLATE_SOURCES_JSON, entity.get(CONF_TEMPLATE_SOURCES, {})),
    ):
        if not isinstance(source_group, Mapping):
            continue
        for source in source_group.values():
            if isinstance(source, Mapping) and isinstance(
                source.get(ATTR_ENTITY_ID), str
            ):
                sources[source[ATTR_ENTITY_ID]] = field_name

    camera_source = entity.get(CAMERA_SOURCE_ENTITY_OPTION)
    if isinstance(camera_source, str):
        sources[camera_source] = CONF_DOMAIN_OPTIONS_JSON
    tariff_source = entity.get("utility_meter_tariff_entity")
    if isinstance(tariff_source, str) and tariff_source:
        sources[tariff_source] = CONF_DOMAIN_OPTIONS_JSON
    for hook in entity.get(CONF_EVENT_HOOKS, []):
        if not isinstance(hook, Mapping) or hook.get("trigger") != "state":
            continue
        entity_ids = hook.get(ATTR_ENTITY_ID, [])
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]
        for entity_id in entity_ids:
            if isinstance(entity_id, str):
                sources[entity_id] = CONF_EVENT_HOOKS_JSON
    return sources


def _iter_option_entities(options: Mapping):
    """Yield well-formed persisted entities without trusting stored payloads."""
    devices = options.get(ATTR_DEVICES, {})
    if not isinstance(devices, Mapping):
        return
    for entities in devices.values():
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if isinstance(entity, Mapping):
                yield entity


def _dependency_graph(
    hass, ignored_entity_id: str | None = None
) -> dict[str, set[str]]:
    """Build the explicit Virtual Layer entity dependency graph."""
    graph = {}
    for entry in hass.config_entries.async_entries(COMPONENT_DOMAIN):
        for entity in _iter_option_entities(entry.options):
            entity_id = _virtual_entity_id(entity)
            if entity_id is None or entity_id == ignored_entity_id:
                continue
            graph[entity_id] = set(_entity_dependency_sources(entity))
    return graph


def _has_dependency_path(graph: dict[str, set[str]], start: str, target: str) -> bool:
    """Return whether ``start`` reaches ``target`` through explicit sources."""
    pending = [start]
    visited = set()
    while pending:
        entity_id = pending.pop()
        if entity_id == target:
            return True
        if entity_id in visited:
            continue
        visited.add(entity_id)
        pending.extend(graph.get(entity_id, ()))
    return False


def _validate_virtual_dependency_cycle(
    hass,
    entity: Mapping,
    replacing_entity_id: str | None = None,
) -> None:
    """Reject UI configurations that introduce a direct dependency cycle."""
    entity_id = _virtual_entity_id(entity)
    if entity_id is None:
        return

    graph = _dependency_graph(hass, replacing_entity_id)
    graph.pop(entity_id, None)
    sources = _entity_dependency_sources(entity)
    graph[entity_id] = set(sources)
    for source_entity_id, field_name in sources.items():
        if _has_dependency_path(graph, source_entity_id, entity_id):
            raise InvalidEntityReference(field_name)


def _validate_virtual_entity_id_available(
    hass,
    entity: Mapping,
    replacing_entity_id: str | None = None,
) -> None:
    """Reject IDs that Home Assistant cannot assign to this virtual entity."""
    entity_id = _virtual_entity_id(entity)
    if entity_id is None or entity_id == replacing_entity_id:
        return

    for entry in hass.config_entries.async_entries(COMPONENT_DOMAIN):
        for configured_entity in _iter_option_entities(entry.options):
            if _virtual_entity_id(configured_entity) == entity_id:
                raise EntityIdAlreadyUsed

    if er.async_get(hass).async_get(entity_id) is not None:
        raise EntityIdAlreadyUsed
    if hass.states.get(entity_id) is not None:
        raise EntityIdAlreadyUsed


def _air_quality_default_icon(platform, *names) -> str:
    """Use one default icon for air-quality names across source integrations."""
    return aq_options.default_air_quality_icon(platform, *names)


def _build_entity_config(
    user_input: dict[str, Any],
    schema=None,
    validate_domain_options=None,
    *,
    validate_platform: bool = True,
) -> tuple[str, dict[str, Any]]:
    user_input = _flatten_entity_form_sections(user_input)
    device_name = _text_default(user_input.get(CONF_DEVICE_NAME)).strip()
    entity_name = _text_default(user_input.get(CONF_ENTITY_NAME)).strip()
    platform = user_input.get(CONF_PLATFORM)

    if not device_name:
        raise MissingDeviceName
    if not entity_name:
        raise MissingEntityName

    initial_value = user_input.get(CONF_INITIAL_VALUE, "")
    if platform in DEFAULT_INITIAL_VALUES and initial_value == DEFAULT_ENTITY_VALUE:
        initial_value = DEFAULT_INITIAL_VALUES[platform]
    if platform == "climate" and (
        not isinstance(initial_value, str)
        or initial_value.lower() not in CLIMATE_INITIAL_VALUES
    ):
        raise InvalidDomainOptions

    entity = {
        CONF_PLATFORM: platform,
        CONF_NAME: entity_name,
        CONF_INITIAL_VALUE: initial_value,
        CONF_INITIAL_AVAILABILITY: user_input[CONF_INITIAL_AVAILABILITY],
        CONF_PERSISTENT: user_input[CONF_PERSISTENT],
    }

    raw_icon = user_input.get(CONF_ICON)
    if raw_icon is not None and not isinstance(raw_icon, str):
        raise InvalidFieldValue(CONF_ICON)
    icon = _text_default(raw_icon).strip() or _air_quality_default_icon(
        platform, entity_name, user_input.get(ATTR_ENTITY_ID), user_input.get(CONF_CLASS)
    )
    if icon:
        try:
            entity[CONF_ICON] = cv.icon(icon)
        except vol.Invalid as err:
            raise InvalidFieldValue(CONF_ICON) from err

    icon_template = repair_legacy_enum_template(
        _text_default(user_input.get(CONF_ICON_TEMPLATE)).strip()
    )
    if icon_template:
        entity[CONF_ICON_TEMPLATE] = icon_template

    entity_id = _text_default(user_input.get(ATTR_ENTITY_ID)).strip()
    if not entity_id:
        entity_id = _default_virtual_entity_id_for_sources(
            platform, entity_name,
            _stored_entity_ids(user_input.get(CONF_SOURCE_ENTITIES_TEXT)),
            device_name,
        )
    if entity_id:
        try:
            entity_id = cv.entity_id(entity_id)
        except vol.Invalid as err:
            raise InvalidEntityId from err
        if not entity_id.startswith(f"{platform}."):
            raise InvalidEntityId
        entity[ATTR_ENTITY_ID] = entity_id

    source_entities = _parse_source_entities(
        user_input.get(CONF_SOURCE_ENTITIES_TEXT, "")
    )
    if source_entities:
        entity[CONF_SOURCE_ENTITIES] = source_entities

    if platform == "sensor" and cv.boolean(user_input.get("utility_meter_enabled", False)):
        if len(source_entities) != 1 or not source_entities[0].startswith("sensor."):
            raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)
        cycle = user_input.get("utility_meter_cycle", "monthly")
        if cycle not in meter.CYCLES:
            raise InvalidFieldValue("utility_meter_cycle", "invalid_domain_options")
        entity["utility_meter_enabled"] = True
        entity["utility_meter_cycle"] = cycle

    if (
        platform == "climate"
        and (
            calibration_template := user_input.get(
                CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
            )
        )
        is not None
    ):
        calibration_template = repair_legacy_enum_template(
            _text_default(calibration_template)
        ).strip()
        if calibration_template:
            entity[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE] = calibration_template

    if platform == "climate":
        try:
            entity[bc.CALIBRATION_ENABLED] = cv.boolean(
                user_input.get(bc.CALIBRATION_ENABLED, False)
            )
            entity[bc.ENABLED] = cv.boolean(user_input.get(bc.ENABLED, False))
            formula = user_input.get(bc.FORMULA, bc.DEFAULT_FORMULA)
            if not isinstance(formula, str) or not formula.strip():
                raise ValueError("Dynamic boiler formula is required")
            entity[bc.FORMULA] = formula
            entity[sc.ENABLED] = cv.boolean(user_input.get(sc.ENABLED, False))
            for key, (low, high) in sc.BOUNDS.items():
                value = bc.finite(user_input.get(key, sc.DEFAULTS[key]))
                if value is None or not low <= value <= high:
                    raise ValueError("Invalid setpoint compensation option")
                entity[key] = value
            if entity[sc.ENABLED] and entity[bc.ENABLED]:
                # One controller owns the unit's setpoint.
                raise ValueError("Setpoint compensation and boiler control are exclusive")
            for key, default in bc.FLOOR_DEFAULTS.items():
                entity[key] = user_input.get(key, default)
            for key, (low, high) in bc.FLOOR_BOUNDS.items():
                value = bc.finite(entity[key])
                if value is None or not low <= value <= high:
                    raise ValueError("Invalid floor compensation option")
                entity[key] = value
            if entity["room_aggregation"] not in {"average", "coldest", "weighted"}:
                raise ValueError("Invalid room aggregation")
            weights = entity["room_weights"]
            if not isinstance(weights, dict) or any(bc.finite(v) is None or not 0 <= float(v) <= 100 for v in weights.values()):
                raise ValueError("Invalid room weights")
        except (TypeError, ValueError, TemplateError, vol.Invalid) as err:
            raise InvalidDomainOptions from err
        try:
            room_sensors = _parse_source_entities(
                user_input.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
            )
        except InvalidEntityReference as err:
            raise InvalidEntityReference(
                CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID
            ) from err
        if room_sensors:
            try:
                room_sensors = [cv.entity_id(sensor) for sensor in room_sensors]
            except vol.Invalid as err:
                raise InvalidEntityReference(
                    CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID
                ) from err
            if any(not sensor.startswith("sensor.") for sensor in room_sensors):
                raise InvalidEntityReference(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
            entity[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID] = room_sensors

    template_sources = _parse_template_sources(
        user_input.get(CONF_TEMPLATE_SOURCES_JSON),
    )
    if template_sources:
        entity[CONF_TEMPLATE_SOURCES] = template_sources

    try:
        value = user_input.get(CONF_PULL_INTERVAL, 0)
        pull_interval = pull_interval_seconds(0 if value in (None, "") else value)
    except vol.Invalid as err:
        raise InvalidFieldValue(CONF_PULL_INTERVAL) from err
    if pull_interval:
        entity[CONF_PULL_INTERVAL] = pull_interval

    for key, default in (
        (CONF_DIAGNOSTIC_INTERVAL, DEFAULT_DIAGNOSTIC_INTERVAL),
        (CONF_ATTRIBUTE_CLEANUP_INTERVAL, 0),
    ):
        try:
            value = pull_interval_seconds(user_input.get(key, default))
        except vol.Invalid as err:
            raise InvalidFieldValue(key) from err
        if value != default:
            entity[key] = value
    if not _boolean_default(user_input.get(CONF_DIAGNOSTIC_DETAILS, True), True):
        entity[CONF_DIAGNOSTIC_DETAILS] = False
    from .attribute_retention import diagnostic_names

    try:
        names = diagnostic_names(user_input.get(CONF_DIAGNOSTIC_ATTRIBUTES, []))
    except vol.Invalid as err:
        raise InvalidFieldValue(CONF_DIAGNOSTIC_ATTRIBUTES) from err
    if names:
        entity[CONF_DIAGNOSTIC_ATTRIBUTES] = names

    value_template = repair_legacy_enum_template(
        _text_default(user_input.get(CONF_VALUE_TEMPLATE)).strip()
    )
    if value_template:
        entity[CONF_VALUE_TEMPLATE] = value_template

    availability_template = repair_legacy_enum_template(
        _text_default(user_input.get(CONF_AVAILABILITY_TEMPLATE)).strip()
    )
    if availability_template:
        entity[CONF_AVAILABILITY_TEMPLATE] = availability_template

    event_hooks = _parse_event_hooks(user_input.get(CONF_EVENT_HOOKS_JSON))
    if event_hooks:
        entity[CONF_EVENT_HOOKS] = event_hooks

    attributes = _parse_json_object(
        user_input.get(CONF_ATTRIBUTES_JSON), CONF_ATTRIBUTES_JSON
    )
    attributes = _normalize_attribute_mapping(attributes, CONF_ATTRIBUTES_JSON)
    attributes = _without_transient_source_attributes(attributes)
    if attributes:
        entity[CONF_ATTRIBUTES] = attributes

    attribute_sources = _parse_attribute_sources(
        user_input.get(CONF_ATTRIBUTE_SOURCES_JSON),
    )
    attribute_sources = _without_transient_source_attributes(attribute_sources)
    if attribute_sources:
        entity[CONF_ATTRIBUTE_SOURCES] = attribute_sources

    attribute_templates = _parse_json_object(
        user_input.get(CONF_ATTRIBUTE_TEMPLATES_JSON),
        CONF_ATTRIBUTE_TEMPLATES_JSON,
    )
    attribute_templates = _normalize_attribute_mapping(
        attribute_templates,
        CONF_ATTRIBUTE_TEMPLATES_JSON,
        templates=True,
    )
    attribute_templates = _without_transient_source_attributes(attribute_templates)
    if attribute_templates:
        entity[CONF_ATTRIBUTE_TEMPLATES] = attribute_templates

    native_templates = _parse_native_templates(
        user_input.get(CONF_NATIVE_TEMPLATES_JSON),
    )
    native_value_templates = user_input.get(CONF_NATIVE_VALUE_TEMPLATES, {})
    if not isinstance(native_value_templates, Mapping):
        raise InvalidJson(CONF_NATIVE_TEMPLATES_JSON)
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()):
        native_templates.pop(property_name, None)
        template_value = native_value_templates.get(property_name)
        if template_value is None:
            continue
        if not isinstance(template_value, str):
            raise InvalidJson(CONF_NATIVE_TEMPLATES_JSON)
        template_value = repair_legacy_enum_template(template_value).strip()
        if template_value:
            native_templates[property_name] = template_value
    if platform == "sensor" and user_input.get("sensor_unit", "template") != "template":
        unit = aq_options.normalize_unit(user_input["sensor_unit"])
        allowed_units = {aq_options.normalize_unit(str(unit))
                         for values in DEVICE_CLASS_UNITS.values() for unit in values if unit}
        if unit not in allowed_units:
            raise InvalidDomainOptions
        native_templates["native_unit_of_measurement"] = _literal_template(unit)
    if platform == "climate":
        # A virtual climate always advertises whole-degree targets. Remove the
        # legacy/source helper on save so Matter cannot rediscover a 0.5°C
        # capability from persisted configuration.
        native_templates.pop("target_temperature_step", None)
        room_sensors = entity.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID, [])
        if room_sensors:
            room_sensor_values = ", ".join(
                "states(" + repr(sensor) + ") | float(none)"
                for sensor in room_sensors
            )
            native_templates["current_temperature"] = (
                "{% set values = ["
                + room_sensor_values
                + "] | select('is_number') | map('float') | list %}"
                "{{ (values | average) if values else none }}"
            )
            if entity.get(bc.ENABLED):
                native_templates["current_temperature"] = (
                    "{% set ns = namespace(values=[]) %}"
                    "{% for sensor in " + repr(room_sensors) + " %}"
                    "{% set value = states(sensor) | float(none) %}"
                    "{% set unit = state_attr(sensor, 'unit_of_measurement') or '°C' %}"
                    "{% if is_number(value) and unit in ['°C', '°F', 'K'] %}"
                    "{% set value = (value - 32) * 5 / 9 if unit == '°F' "
                    "else value - 273.15 if unit == 'K' else value %}"
                    "{% if is_number(value) %}{% set ns.values = ns.values + [value] %}{% endif %}"
                    "{% endif %}{% endfor %}"
                    "{{ (ns.values | average) if ns.values else none }}"
                )
            for name in list(template_sources):
                if name == "boiler_room_temperature" or name.startswith(
                    "boiler_room_temperature_"
                ):
                    template_sources.pop(name)
            for index, room_sensor in enumerate(room_sensors, start=1):
                template_sources[f"boiler_room_temperature_{index}"] = {
                    ATTR_ENTITY_ID: room_sensor,
                    CONF_ATTRIBUTE: "state",
                }
            entity[CONF_TEMPLATE_SOURCES] = template_sources
        if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE in entity:
            boiler_source = next(
                (source for source in source_entities if source.startswith("climate.")),
                None,
            )
            if boiler_source:
                attribute_templates.setdefault(
                    "boiler_water_target_temperature",
                    "{{ state_attr(" + repr(boiler_source) + ", 'temperature') }}",
                )
                attribute_templates.setdefault(
                    "boiler_water_current_temperature",
                    "{{ state_attr(" + repr(boiler_source)
                    + ", 'current_temperature') }}",
                )
            entity[CONF_ATTRIBUTE_TEMPLATES] = attribute_templates
    if platform == "air_quality":
        matter_air_quality = user_input.get(CONF_MATTER_AIR_QUALITY, "source")
        if matter_air_quality not in MATTER_AIR_QUALITY_LEVELS:
            raise InvalidDomainOptions
        if matter_air_quality != "source":
            native_templates["air_quality"] = _literal_template(matter_air_quality)
    if platform in ("sensor", "air_quality"):
        if CONF_AIR_QUALITY_LOGIC in user_input:
            try:
                recipe = aq_options.normalize(user_input[CONF_AIR_QUALITY_LOGIC])
                if recipe["mode"] == "automatic":
                    recipe = aq_options.normalize({**recipe, "per_source": user_input.get("air_quality_per_source", recipe.get("per_source", False))})
            except (TypeError, ValueError, vol.Invalid) as err:
                raise InvalidDomainOptions from err
            recipe["generated_template"] = aq_options.generate(recipe)
            entity[CONF_AIR_QUALITY_LOGIC] = recipe
    if platform == "media_player":
        try:
            entity[CONF_MATTERBRIDGE_CONTROLS_ENABLED] = cv.boolean(
                user_input.get(CONF_MATTERBRIDGE_CONTROLS_ENABLED, False)
            )
        except vol.Invalid as err:
            raise InvalidDomainOptions from err
        try:
            entity[CONF_MATTERBRIDGE_CONTROL_LABEL] = control_label(
                user_input.get(CONF_MATTERBRIDGE_CONTROL_LABEL, DEFAULT_CONTROL_LABEL)
            ) or DEFAULT_CONTROL_LABEL
        except ValueError as err:
            if entity[CONF_MATTERBRIDGE_CONTROLS_ENABLED]:
                raise InvalidDomainOptions from err
            # A damaged optional label must not block turning controls off.
            entity[CONF_MATTERBRIDGE_CONTROL_LABEL] = DEFAULT_CONTROL_LABEL
        priority = user_input.get(CONF_MEDIA_PLAYER_SOURCE_PRIORITY)
        if priority is not None:
            if not isinstance(priority, list):
                raise InvalidDomainOptions
            source_entities = _stored_entity_ids(
                user_input.get(CONF_SOURCE_ENTITIES_TEXT, "")
            )
            applied = _apply_media_player_source_priorities(
                {CONF_NATIVE_VALUE_TEMPLATES: native_templates},
                {
                    property_name: priority
                    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES["media_player"]
                },
                source_entities,
            )
            native_templates = applied[CONF_NATIVE_VALUE_TEMPLATES]
            entity[CONF_MEDIA_PLAYER_SOURCE_PRIORITIES] = applied[
                CONF_MEDIA_PLAYER_SOURCE_PRIORITIES
            ]
    if native_templates:
        entity[CONF_NATIVE_TEMPLATES] = native_templates

    command_actions = _parse_command_actions(
        user_input.get(CONF_COMMAND_ACTIONS_JSON),
        platform,
    )
    if command_actions:
        entity[CONF_COMMAND_ACTIONS] = command_actions

    domain_options = _parse_domain_options(
        user_input.get(CONF_DOMAIN_OPTIONS_JSON),
    )
    if platform == "climate":
        # This was a persisted legacy option. The entity always exposes a
        # whole-degree step, including to Matter bridges.
        domain_options.pop("target_temperature_step", None)
    if platform == "light":
        domain_options.pop(CONF_MATTER_LIGHT_TYPE, None)
        matter_light_type = user_input.get(CONF_MATTER_LIGHT_TYPE, "dimmable")
        if matter_light_type not in MATTER_LIGHT_TYPES:
            raise InvalidDomainOptions
        domain_options[CONF_MATTER_LIGHT_TYPE] = matter_light_type
        from .light import light_command_options

        try:
            domain_options.update(light_command_options(user_input))
        except (vol.Invalid, TypeError, ValueError, OverflowError) as err:
            raise InvalidDomainOptions from err
        for field_name, maximum in (
            (CONF_LIGHT_RESPONSE_DELAY, 30),
            (CONF_LIGHT_RESPONSE_RETRIES, 10),
        ):
            try:
                value = int(user_input.get(field_name, 2))
            except (TypeError, ValueError, OverflowError) as err:
                raise InvalidDomainOptions from err
            if not 0 <= value <= maximum:
                raise InvalidDomainOptions
            domain_options[field_name] = value
        domain_options[CONF_LIGHT_IGNORE_UNRESPONSIVE] = cv.boolean(
            user_input.get(CONF_LIGHT_IGNORE_UNRESPONSIVE, True)
        )
        if len(source_entities) > 1:
            # This is the strict alternative to the generated resilient
            # multi-light availability helper. It is deliberately explicit:
            # a user can require every selected bulb to answer before showing
            # the virtual light as available.
            generated_availability = {
                joiner: "{{ " + joiner.join(
                    f"states({entity_id!r}) not in ['unknown', 'unavailable']"
                    for entity_id in source_entities
                ) + " }}"
                for joiner in (" and ", " or ")
            }
            if entity.get(CONF_AVAILABILITY_TEMPLATE) in generated_availability.values():
                joiner = (
                    " or " if domain_options[CONF_LIGHT_IGNORE_UNRESPONSIVE]
                    else " and "
                )
                entity[CONF_AVAILABILITY_TEMPLATE] = generated_availability[joiner]
    elif platform == "climate":
        for field_name in CLIMATE_MODE_LIST_FIELDS:
            if field_name in user_input:
                if not isinstance(user_input[field_name], list):
                    raise InvalidDomainOptions
                domain_options.pop(field_name, None)
                domain_options[field_name] = list(user_input[field_name])
        for field_name in CLIMATE_CURRENT_MODE_FIELDS:
            if field_name in user_input:
                domain_options.pop(field_name, None)
                value = str(user_input.get(field_name, "") or "").strip()
                if value:
                    domain_options[field_name] = value
        for field_name in CLIMATE_SCALAR_FORM_FIELDS:
            if field_name not in user_input:
                continue
            domain_options.pop(field_name, None)
            value = user_input[field_name]
            if field_name in {"hvac_action", "temperature_unit"}:
                value = str(value or "").strip()
                if value:
                    domain_options[field_name] = value
            elif value is not None:
                domain_options[field_name] = value
    elif platform == "fan":
        for field_name in FAN_FORM_FIELDS:
            if field_name not in user_input:
                continue
            domain_options.pop(field_name, None)
            value = user_input[field_name]
            if field_name == FAN_MODE_LIST_FIELD:
                if not isinstance(value, list):
                    raise InvalidDomainOptions
                domain_options[field_name] = list(value)
            elif field_name in {"preset_mode", "current_direction"}:
                value = str(value or "").strip()
                if value:
                    domain_options[field_name] = value
            elif field_name == "percentage" and value is None:
                continue
            else:
                domain_options[field_name] = value
    elif platform == "humidifier":
        for field_name in HUMIDIFIER_FORM_FIELDS:
            if field_name not in user_input:
                continue
            domain_options.pop(field_name, None)
            value = user_input[field_name]
            if field_name == HUMIDIFIER_MODE_LIST_FIELD:
                if not isinstance(value, list):
                    raise InvalidDomainOptions
                domain_options[field_name] = list(value)
            elif field_name in {
                "class",
                "action",
                HUMIDIFIER_CURRENT_MODE_FIELD,
            }:
                value = str(value or "").strip()
                if value:
                    domain_options[field_name] = value
            elif value is not None:
                domain_options[field_name] = value
    elif platform == "alarm_control_panel":
        domain_options.pop(CONF_ALARM_CODE, None)
        if CONF_ALARM_CODE in user_input:
            code = user_input[CONF_ALARM_CODE]
            if code is not None and not isinstance(code, (str, int)) or isinstance(code, bool):
                raise InvalidDomainOptions
            code = str(code or "").strip()
            if len(code) > ALARM_CODE_MAX_LENGTH:
                raise InvalidDomainOptions
            if code:
                domain_options[CONF_ALARM_CODE] = code
    elif platform == "camera":
        patrol_fields = CAMERA_PATROL_FORM_FIELDS
        for field_name in patrol_fields:
            domain_options.pop(field_name, None)
            if field_name in user_input:
                value = user_input[field_name]
                if field_name in {CONF_FRIGATE_RECORDING_SWITCH, CONF_FRIGATE_MQTT_RECORDINGS_TOPIC} and not value:
                    continue
                if field_name == CONF_ONVIF_PATROL_TARGET:
                    value = str(value or "").strip()
                    if value:
                        try:
                            value = cv.entity_id(value)
                        except vol.Invalid as err:
                            raise InvalidEntityReference(field_name) from err
                        if not value.startswith("camera."):
                            raise InvalidEntityReference(field_name)
                    else:
                        continue
                domain_options[field_name] = value

    # The hold time is deliberately a dedicated UI-only control rather than a
    # binary-sensor platform option. It is encoded into an automatic helper so
    # the runtime remains compatible with existing stored entity records.
    if (
        platform == "binary_sensor"
        and domain_options.get(CONF_CLASS) == "motion"
        and CONF_MOTION_HOLD_MINUTES in user_input
    ):
        try:
            motion_hold_minutes = detection_minutes(user_input[CONF_MOTION_HOLD_MINUTES])
        except (TypeError, ValueError, OverflowError, vol.Invalid) as err:
            raise InvalidDomainOptions from err
        if not 0 <= motion_hold_minutes <= MOTION_HOLD_MINUTES_MAX:
            raise InvalidDomainOptions
        detection_logic = user_input.get(CONF_MOTION_DETECTION_LOGIC, "majority")
        if not isinstance(detection_logic, str) or detection_logic not in {"majority", "two_thirds", "one_third", "any_active", "all_active"}:
            raise InvalidDomainOptions
        variable_names = []
        existing_variables: set[str] = set()
        for source_entity_id in source_entities:
            variable_names.append(
                _source_variable_name(source_entity_id, existing_variables)
            )
        current_template = entity.get(CONF_VALUE_TEMPLATE, "")
        current_hold_seconds = _motion_hold_minutes_default(
            {CONF_VALUE_TEMPLATE: current_template}
        ) * 60
        generated_template = _presence_motion_helper_template(
            source_entities,
            variable_names,
            "motion",
            current_hold_seconds,
            detection_logic,
        )
        # Changing the setting updates an automatic helper but never replaces
        # a user-authored state template.
        if current_template == generated_template:
            entity[CONF_VALUE_TEMPLATE] = _presence_motion_helper_template(
                source_entities,
                variable_names,
                "motion",
                motion_hold_minutes * 60,
                detection_logic,
            )
        domain_options.pop(CONF_MOTION_HOLD_MINUTES, None)
        domain_options.pop(CONF_MOTION_DETECTION_LOGIC, None)
        entity[CONF_MOTION_HOLD_MINUTES] = motion_hold_minutes
        entity[CONF_MOTION_DETECTION_LOGIC] = detection_logic
    elif platform == "binary_sensor" and CONF_MOTION_HOLD_MINUTES in user_input:
        try:
            motion_hold_minutes = detection_minutes(user_input[CONF_MOTION_HOLD_MINUTES])
        except (TypeError, ValueError, OverflowError, vol.Invalid) as err:
            raise InvalidDomainOptions from err
        detection_logic = user_input.get(CONF_MOTION_DETECTION_LOGIC, "majority")
        if (
            not 0 <= motion_hold_minutes <= MOTION_HOLD_MINUTES_MAX
            or detection_logic
            not in {"majority", "two_thirds", "one_third", "any_active", "all_active"}
        ):
            raise InvalidDomainOptions
        domain_options.pop(CONF_MOTION_HOLD_MINUTES, None)
        domain_options.pop(CONF_MOTION_DETECTION_LOGIC, None)
        entity[CONF_MOTION_HOLD_MINUTES] = motion_hold_minutes
        entity[CONF_MOTION_DETECTION_LOGIC] = detection_logic
    if platform == "climate":
        # Boiler controls are dedicated UI fields; stale values embedded in
        # legacy advanced options must not override the submitted choices.
        for field_name in (
            *bc.FLOOR_DEFAULTS,
            *sc.OPTION_KEYS,
            bc.CALIBRATION_ENABLED,
            bc.ENABLED,
            bc.FORMULA,
            CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
        ):
            domain_options.pop(field_name, None)
    entity.update(domain_options)
    if platform == "sensor":
        try:
            enabled = cv.boolean(user_input.get("utility_meter_enabled", False))
            # Disabled/broken meters must remain editable. Preserve their
            # settings for re-enabling, but validate only active meter options.
            settings = meter.options(user_input) if enabled else {
                key: user_input.get(meter.PREFIX + key, default)
                for key, default in meter.DEFAULTS.items()
            }
            settings["enabled"] = enabled
            for key in settings:
                entity.pop(meter.PREFIX + key, None)
            if enabled or any(value != meter.DEFAULTS[key] for key, value in settings.items()):
                entity.update({meter.PREFIX + key: value for key, value in settings.items()})
            if settings["enabled"]:
                # Ordinary sensors start as unknown; enabling a meter must
                # provide a numeric zero without requiring an unrelated field.
                if initial_value in (None, "", "unknown", "unavailable"):
                    initial_value = "0"
                    entity[CONF_INITIAL_VALUE] = initial_value
                try:
                    initial_number = meter.number(initial_value)
                    if initial_number < 0 and not settings["net_consumption"]:
                        raise vol.Invalid("Negative consumption requires net mode")
                except vol.Invalid as err:
                    raise InvalidFieldValue(CONF_INITIAL_VALUE, "invalid_domain_options") from err
                if settings["tariff_entity"]:
                    cv.entity_id(settings["tariff_entity"])
                    if settings["tariff_entity"] == entity_id or not settings["tariff"]:
                        raise vol.Invalid("Select a tariff name and a different selector")
                correction = user_input.get("utility_meter_current_value", "")
                if correction != "":
                    try:
                        value = meter.number(correction)
                    except vol.Invalid as err:
                        raise InvalidFieldValue("utility_meter_current_value", "invalid_domain_options") from err
                    if value < 0 and not settings["net_consumption"]:
                        raise InvalidFieldValue("utility_meter_current_value", "invalid_domain_options")
                    entity["utility_meter_correction"] = str(value)
                    entity["utility_meter_correction_id"] = uuid.uuid4().hex
                previous = user_input.get("utility_meter_previous_period_value", "")
                if previous != "":
                    try:
                        value = meter.number(previous)
                    except vol.Invalid as err:
                        raise InvalidFieldValue(
                            "utility_meter_previous_period_value",
                            "invalid_domain_options",
                        ) from err
                    if value < 0 and not settings["net_consumption"]:
                        raise InvalidFieldValue(
                            "utility_meter_previous_period_value",
                            "invalid_domain_options",
                        )
                    if settings["cycle"] == "none":
                        raise InvalidFieldValue(
                            "utility_meter_previous_period_value",
                            "invalid_domain_options",
                        )
                    entity["utility_meter_previous_period_correction"] = str(value)
                    entity["utility_meter_previous_period_correction_id"] = uuid.uuid4().hex
                if settings["cycle"] == "none":
                    entity.pop("utility_meter_previous_period_correction", None)
                    entity.pop("utility_meter_previous_period_correction_id", None)
            else:
                entity.pop("utility_meter_correction", None)
                entity.pop("utility_meter_correction_id", None)
                entity.pop("utility_meter_previous_period_correction", None)
                entity.pop("utility_meter_previous_period_correction_id", None)
        except (ValueError, TypeError, vol.Invalid) as err:
            if isinstance(err, vol.Invalid) and err.path:
                raise InvalidFieldValue(str(err.path[0]), "invalid_domain_options") from err
            raise InvalidDomainOptions from err
    if platform == "air_quality":
        # Do not label a categorical state as a numeric PM2.5 measurement.
        for key in ("device_class", "state_class", "unit_of_measurement", "class"):
            entity.pop(key, None)
        for field in (CONF_ATTRIBUTES, CONF_ATTRIBUTE_SOURCES, CONF_ATTRIBUTE_TEMPLATES):
            values = entity.get(field)
            if isinstance(values, dict):
                for key in ("device_class", "state_class", "unit_of_measurement"):
                    values.pop(key, None)

    enabled = user_input.get(CONF_PRESENCE_ENABLED_INPUT, False)
    if not isinstance(enabled, bool):
        raise InvalidFieldValue(CONF_PRESENCE_ENABLED_INPUT, "invalid_local_presence")
    if enabled:
        if platform != "device_tracker":
            raise InvalidDomainOptions
        raw_presence = {
            "wifi_entities": user_input.get("presence_wifi_entities", []),
            "ble_timeout": user_input.get("presence_ble_timeout", 120),
            "ble_min_rssi": user_input.get("presence_ble_min_rssi", -90),
        }
        for key in ("wifi_ssids", "ble_addresses", "ble_sources"):
            raw_presence[key] = _multiline_list_default(user_input.get("presence_" + key, "ab_gateway" if key == "ble_sources" else "")).splitlines()
            raw_presence[key] = [item for item in raw_presence[key] if item.strip()]
        try:
            entity[CONF_LOCAL_PRESENCE] = normalize_local_presence(raw_presence)
        except vol.Invalid as err:
            field = "presence_" + err.path[0] if err.path and err.path[0] in LOCAL_PRESENCE_DEFAULTS else CONF_PRESENCE_ENABLED_INPUT
            raise InvalidFieldValue(field, "invalid_local_presence") from err

    polygon_geojson_value = user_input.get(CONF_POLYGON_GEOJSON_JSON)
    polygon_catalog_ids = user_input.get(CONF_POLYGON_CATALOG_IDS, [])
    if not isinstance(polygon_catalog_ids, list) or any(not isinstance(key, str) or not key for key in polygon_catalog_ids):
        raise InvalidFieldValue(CONF_POLYGON_CATALOG_IDS, "invalid_domain_options")
    polygon_files = [
        item.strip()
        for item in _multiline_list_default(
            user_input.get(CONF_POLYGON_FILES_TEXT)
        ).splitlines()
        if item.strip()
    ]
    polygon_person = _text_default(user_input.get(CONF_POLYGON_PERSON)).strip()
    if polygon_person:
        try:
            polygon_person = cv.entity_id(polygon_person)
        except vol.Invalid as err:
            raise InvalidEntityReference(CONF_POLYGON_PERSON) from err
        if not polygon_person.startswith("person."):
            raise InvalidEntityReference(CONF_POLYGON_PERSON)
    polygon_rules_value = user_input.get(CONF_POLYGON_TRACKER_RULES_JSON)
    polygon_anchors_value = user_input.get(CONF_POLYGON_ESPRESENSE_ANCHORS_JSON)
    if any(
        (
            polygon_geojson_value,
            polygon_catalog_ids,
            polygon_files,
            polygon_person,
            polygon_rules_value,
            polygon_anchors_value,
        )
    ):
        if platform != "device_tracker":
            raise InvalidDomainOptions
        try:
            polygon_distance = positive_tick(
                user_input.get(CONF_POLYGON_DISTANCE_INPUT, 300),
            )
            if polygon_distance < 1:
                raise vol.Invalid("polygon distance must be at least 1 meter")
        except vol.Invalid as err:
            raise InvalidDomainOptions from err
        polygon = {
            CONF_POLYGON_FILES: polygon_files,
            CONF_POLYGON_STRATEGY: user_input.get(
                CONF_POLYGON_STRATEGY_INPUT,
                "majority",
            ),
            CONF_POLYGON_DISTANCE_METERS: polygon_distance,
            CONF_POLYGON_AWAY_STATE: str(
                user_input.get(
                    CONF_POLYGON_AWAY_STATE_INPUT,
                    "not_home",
                )
            ).strip(),
            CONF_POLYGON_TRACKER_RULES: repair_legacy_template_data(
                _parse_json_object(
                    polygon_rules_value,
                    CONF_POLYGON_TRACKER_RULES_JSON,
                )
            ),
        }
        if polygon_catalog_ids:
            polygon[CATALOG_IDS] = list(dict.fromkeys(polygon_catalog_ids))
        if polygon_geojson_value:
            polygon[CONF_POLYGON_GEOJSON] = _parse_json_object(
                polygon_geojson_value,
                CONF_POLYGON_GEOJSON_JSON,
            )
            try:
                parse_geojson_zones(polygon[CONF_POLYGON_GEOJSON])
            except (TypeError, ValueError) as err:
                raise InvalidJson(CONF_POLYGON_GEOJSON_JSON) from err
        if polygon_person:
            polygon[CONF_POLYGON_PERSON_ENTITY] = polygon_person
        if polygon_anchors_value:
            polygon[CONF_POLYGON_ESPRESENSE_ANCHORS] = _parse_json_object(
                polygon_anchors_value, CONF_POLYGON_ESPRESENSE_ANCHORS_JSON
            )
        anchors = polygon.get(CONF_POLYGON_ESPRESENSE_ANCHORS, {})
        dawarich_source = bool(
            user_input.get(CONF_DAWARICH_URL_INPUT)
            and user_input.get(CONF_DAWARICH_ENABLED_INPUT, True)
        )
        if not source_entities and not polygon_person and not anchors and not dawarich_source and not entity.get(CONF_LOCAL_PRESENCE):
            raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)
        if any(
            not source_entity_id.startswith("device_tracker.")
            and source_entity_id not in anchors
            and source_entity_id not in entity.get(CONF_LOCAL_PRESENCE, {}).get("wifi_entities", [])
            for source_entity_id in source_entities
        ):
            raise InvalidEntityReference(CONF_SOURCE_ENTITIES_TEXT)
        if set(polygon[CONF_POLYGON_TRACKER_RULES]) - set(source_entities):
            raise InvalidEntityReference(CONF_POLYGON_TRACKER_RULES_JSON)
        entity[CONF_POLYGONAL_ZONE] = polygon

    dawarich_url = _text_default(user_input.get(CONF_DAWARICH_URL_INPUT)).strip()
    dawarich_api_key = _text_default(
        user_input.get(CONF_DAWARICH_API_KEY_INPUT)
    ).strip()
    enabled = user_input.get(CONF_DAWARICH_ENABLED_INPUT, bool(dawarich_url or dawarich_api_key))
    if not isinstance(enabled, bool):
        raise InvalidFieldValue(CONF_DAWARICH_ENABLED_INPUT, "invalid_dawarich_config")
    if enabled:
        if platform != "device_tracker":
            raise InvalidDomainOptions
        person = user_input.get(CONF_DAWARICH_PERSON_INPUT, "")
        if isinstance(person, list):
            if len(person) > 1:
                raise InvalidFieldValue(CONF_DAWARICH_PERSON_INPUT, "invalid_dawarich_config")
            person = person[0] if person else ""
        dawarich_config = {
            CONF_DAWARICH_URL: dawarich_url,
            CONF_DAWARICH_API_KEY: dawarich_api_key,
            CONF_DAWARICH_AUTH_MODE: user_input.get(
                CONF_DAWARICH_AUTH_MODE_INPUT, "bearer"
            ),
            CONF_DAWARICH_POLL_INTERVAL: user_input.get(CONF_DAWARICH_POLL_INTERVAL_INPUT, 60),
            CONF_DAWARICH_HISTORY_LIMIT: user_input.get(CONF_DAWARICH_HISTORY_LIMIT_INPUT, 10),
            CONF_DAWARICH_PERSON_ENTITY: person,
            CONF_DAWARICH_MEMBER: user_input.get(CONF_DAWARICH_MEMBER_INPUT, ""),
            "verify_ssl": user_input.get(CONF_DAWARICH_VERIFY_SSL_INPUT, False),
            "request_timeout": user_input.get(CONF_DAWARICH_REQUEST_TIMEOUT_INPUT, 15),
            "include_visits": user_input.get(CONF_DAWARICH_INCLUDE_VISITS_INPUT, True),
            "visit_lookback_days": user_input.get(CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT, 30),
            "max_age_seconds": user_input.get(CONF_DAWARICH_MAX_AGE_SECONDS_INPUT, 86400),
            "max_accuracy": user_input.get(CONF_DAWARICH_MAX_ACCURACY_INPUT, 200),
        }
        try:
            entity[CONF_DAWARICH] = normalize_dawarich_config(dawarich_config)
        except vol.Invalid as err:
            field = {
                CONF_DAWARICH_URL: CONF_DAWARICH_URL_INPUT,
                CONF_DAWARICH_API_KEY: CONF_DAWARICH_API_KEY_INPUT,
                CONF_DAWARICH_AUTH_MODE: CONF_DAWARICH_AUTH_MODE_INPUT,
                CONF_DAWARICH_POLL_INTERVAL: CONF_DAWARICH_POLL_INTERVAL_INPUT,
                CONF_DAWARICH_HISTORY_LIMIT: CONF_DAWARICH_HISTORY_LIMIT_INPUT,
                CONF_DAWARICH_PERSON_ENTITY: CONF_DAWARICH_PERSON_INPUT,
                CONF_DAWARICH_MEMBER: CONF_DAWARICH_MEMBER_INPUT,
                "verify_ssl": CONF_DAWARICH_VERIFY_SSL_INPUT,
                "request_timeout": CONF_DAWARICH_REQUEST_TIMEOUT_INPUT,
                "include_visits": CONF_DAWARICH_INCLUDE_VISITS_INPUT,
                "visit_lookback_days": CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT,
                "max_age_seconds": CONF_DAWARICH_MAX_AGE_SECONDS_INPUT,
                "max_accuracy": CONF_DAWARICH_MAX_ACCURACY_INPUT,
            }.get(err.path[0] if err.path else None, CONF_DAWARICH_ENABLED_INPUT)
            raise InvalidFieldValue(field, "invalid_dawarich_config") from None
    if platform == "device_tracker" and user_input.get(CONF_PRESENCE_CLASSIFICATION):
        entity[CONF_PRESENCE_CLASSIFICATION] = True
    _validate_entity_references(entity)

    # Number entities require a native range. Keep a practical default for the
    # UI flow; richer domain options can be added later.
    if platform == "number":
        entity.setdefault(CONF_MIN, DEFAULT_NUMBER_MIN)
        entity.setdefault(CONF_MAX, DEFAULT_NUMBER_MAX)

    if validate_platform:
        _validate_platform_entity(entity, schema, validate_domain_options)

    # A camera alias remains a normal virtual entity, but follows the source
    # camera state and subscribes to it without requiring a handwritten Jinja
    # template in the UI.
    if platform == "camera" and (
        source_entity := entity.get(CAMERA_SOURCE_ENTITY_OPTION)
    ):
        if source_entity == entity.get(ATTR_ENTITY_ID):
            raise InvalidEntityReference(CONF_DOMAIN_OPTIONS_JSON)
        source_entities = list(entity.get(CONF_SOURCE_ENTITIES, []))
        if source_entity not in source_entities:
            source_entities.append(source_entity)
        entity[CONF_SOURCE_ENTITIES] = source_entities
        entity.setdefault(
            CONF_VALUE_TEMPLATE,
            (
                "{{ 'on' }}" if source_entity.startswith("image.")
                else f"{{{{ states('{source_entity}') }}}}"
            ),
        )

    return device_name, entity


def _domain_options_error_field(user_input: Mapping) -> str:
    """Return a visible error location for the selected domain's inputs."""
    if user_input.get(CONF_PLATFORM) in {"climate", "fan", "humidifier", "light"}:
        return "base"
    return CONF_DOMAIN_OPTIONS_JSON


async def _async_build_entity_config(
    hass,
    user_input: dict[str, Any],
    replacing_entity_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build UI entity configuration without importing platform code on the loop."""
    user_input = _flatten_entity_form_sections(user_input)
    user_input.update(_prefill_frigate_camera_stream(hass, user_input))
    platform = user_input[CONF_PLATFORM]
    try:
        schema, validate_domain_options = await hass.async_add_executor_job(
            _platform_validator,
            platform,
        )
    except (AttributeError, ImportError, TypeError, ValueError) as err:
        raise InvalidDomainOptions from err
    device_name, entity = _build_entity_config(
        user_input,
        schema,
        validate_domain_options,
        validate_platform=False,
    )
    _validate_entity_templates(hass, entity)
    # Platform schemas include HA Template validators which must run on the
    # event loop. Validate raw Jinja first so syntax errors stay attached to
    # their visible form field instead of being collapsed into domain options.
    _validate_platform_entity(entity, schema, validate_domain_options)
    _validate_virtual_dependency_cycle(hass, entity, replacing_entity_id)
    _validate_virtual_entity_id_available(hass, entity, replacing_entity_id)
    if user_input.get(CONF_DAWARICH_TEST_INPUT) and entity.get(CONF_DAWARICH):
        config = entity[CONF_DAWARICH]
        person = hass.states.get(config[CONF_DAWARICH_PERSON_ENTITY]) if config[CONF_DAWARICH_PERSON_ENTITY] else None
        try:
            await DawarichClient(async_get_clientsession(hass), config).async_fetch(
                person.name if person else "", include_visit=False,
            )
        except DawarichError as err:
            field = (
                CONF_DAWARICH_API_KEY_INPUT if err.code == "invalid_auth"
                else CONF_DAWARICH_MEMBER_INPUT if err.code in {"member_not_found", "ambiguous_member"}
                else CONF_DAWARICH_TEST_INPUT
            )
            raise InvalidFieldValue(field, "dawarich_" + err.code) from None
    return device_name, entity


def _validate_entity_templates(hass, entity: Mapping) -> None:
    """Reject invalid Jinja syntax while the user can still edit the form."""
    platform = str(entity.get(CONF_PLATFORM, "unknown"))
    configured_entity_id = str(entity.get(ATTR_ENTITY_ID, "not_configured"))

    def _validate(
        value,
        field_name: str,
        template_name: str | None = None,
    ) -> None:
        if not isinstance(value, str) or not value.strip():
            return
        try:
            Template(value, hass).ensure_valid()
        except TemplateError as err:
            template_name = template_name or field_name
            _LOGGER.error(
                "Invalid Virtual Layer Jinja template "
                "(platform=%s, entity_id=%s, field=%s, template=%s): %s",
                platform,
                configured_entity_id,
                field_name,
                template_name,
                err,
            )
            raise InvalidTemplate(field_name, template_name, str(err)) from err

    def _validate_embedded_templates(value, field_name: str, path: str = "") -> None:
        """Validate Jinja nested in an action's data, target, or conditions."""
        if isinstance(value, str):
            # Script actions allow ordinary strings everywhere. Only hand Jinja
            # expressions/statements/comments to the template compiler, so
            # service names and user-facing static text remain plain strings.
            if any(marker in value for marker in ("{{", "{%", "{#")):
                _validate(value, field_name, path or field_name)
            return
        if isinstance(value, Mapping):
            for key, item in value.items():
                key_name = str(key)
                next_path = f"{path}.{key_name}" if path else key_name
                _validate_embedded_templates(item, field_name, next_path)
            return
        if isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                next_path = f"{path}[{index}]"
                _validate_embedded_templates(item, field_name, next_path)

    for field_name in (
        CONF_VALUE_TEMPLATE,
        CONF_AVAILABILITY_TEMPLATE,
        CONF_ICON_TEMPLATE,
        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
        bc.FORMULA,
    ):
        _validate(entity.get(field_name), field_name)

    for attribute_name, template in _mapping_or_empty(
        entity.get(CONF_ATTRIBUTE_TEMPLATES)
    ).items():
        _validate(template, CONF_ATTRIBUTE_TEMPLATES_JSON, attribute_name)

    managed_properties = set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()))
    for property_name, template in _mapping_or_empty(
        entity.get(CONF_NATIVE_TEMPLATES)
    ).items():
        _validate(
            template,
            property_name
            if property_name in managed_properties
            else CONF_NATIVE_TEMPLATES_JSON,
            property_name,
        )

    for hook_index, hook in enumerate(entity.get(CONF_EVENT_HOOKS, []), start=1):
        if not isinstance(hook, Mapping):
            continue
        for field_name in (CONF_VALUE_TEMPLATE, CONF_AVAILABILITY_TEMPLATE):
            _validate(
                hook.get(field_name),
                CONF_EVENT_HOOKS_JSON,
                f"hook_{hook_index}.{field_name}",
            )
        for attribute_name, template in _mapping_or_empty(
            hook.get(CONF_ATTRIBUTE_TEMPLATES)
        ).items():
            _validate(
                template,
                CONF_EVENT_HOOKS_JSON,
                f"hook_{hook_index}.{attribute_name}",
            )

    polygon = entity.get(CONF_POLYGONAL_ZONE)
    if isinstance(polygon, Mapping):
        rules = polygon.get(CONF_POLYGON_TRACKER_RULES, {})
        if isinstance(rules, Mapping):
            for rule_name, rule in rules.items():
                if isinstance(rule, Mapping):
                    _validate(
                        rule.get("condition_template"),
                        CONF_POLYGON_TRACKER_RULES_JSON,
                        f"{rule_name}.condition_template",
                    )

    # cv.SCRIPT_SCHEMA validates an action's structure but deliberately defers
    # templated data compilation until the action runs. Reject malformed Jinja
    # here so users can correct it in the UI instead of discovering it only
    # after a live command fails.
    _validate_embedded_templates(
        entity.get(CONF_COMMAND_ACTIONS),
        CONF_COMMAND_ACTIONS_JSON,
    )


def _make_entity_key() -> str:
    return make_entity_key()


def _ensure_entity_key(
    entity: dict[str, Any], fallback: str | None = None
) -> dict[str, Any]:
    entity = _plain_options(entity)
    entity.setdefault(ATTR_ENTITY_KEY, fallback or _make_entity_key())
    return entity


def _build_device_config(
    user_input: dict[str, Any], device_name: str, hass: HomeAssistant | None = None,
    *, config_entry_id: str | None = None,
) -> dict[str, Any]:
    """Build Home Assistant device metadata from the UI form."""
    device_id = _text_default(user_input.get(CONF_DEVICE_ID)).strip() or str(
        uuid.uuid4()
    )

    device = {
        ATTR_DEVICE_ID: device_id,
        CONF_NAME: _make_device_name(device_name),
    }
    optional_fields = {
        CONF_DEVICE_MANUFACTURER: CONF_MANUFACTURER,
        CONF_DEVICE_MODEL: CONF_MODEL,
        CONF_DEVICE_SW_VERSION: CONF_SW_VERSION,
        CONF_DEVICE_HW_VERSION: CONF_HW_VERSION,
        CONF_DEVICE_SERIAL_NUMBER: CONF_SERIAL_NUMBER,
        CONF_DEVICE_CONFIGURATION_URL: CONF_CONFIGURATION_URL,
        CONF_DEVICE_SUGGESTED_AREA: CONF_SUGGESTED_AREA,
        CONF_DEVICE_VIA_DEVICE_ID: CONF_VIA_DEVICE_ID,
    }
    for form_field, config_field in optional_fields.items():
        value = _text_default(user_input.get(form_field)).strip()
        if form_field == CONF_DEVICE_CONFIGURATION_URL and value:
            if configuration_url_or_none(value) is None:
                raise InvalidConfigurationUrl
        if form_field == CONF_DEVICE_VIA_DEVICE_ID and value and hass is not None:
            if not valid_parent_device(hass, value, device_id, config_entry_id=config_entry_id):
                raise InvalidFieldValue(CONF_DEVICE_VIA_DEVICE_ID)
        if value:
            device[config_field] = value
    return device


def _make_device_name(device_name: str) -> str:
    return device_name.removeprefix("+")


def _plain_options(value, _seen=None, _depth=0):
    """Convert read-only options without following damaged recursive values."""
    if _depth > 100:
        return None
    if _seen is None:
        _seen = set()
    if isinstance(value, Enum):
        return _plain_options(value.value, _seen, _depth + 1)
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            return {
                key: _plain_options(item, _seen, _depth + 1)
                for key, item in value.items()
            }
        finally:
            _seen.remove(identity)
    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            items = [_plain_options(item, _seen, _depth + 1) for item in value]
            return tuple(items) if isinstance(value, tuple) else items
        finally:
            _seen.remove(identity)
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - damaged legacy values must remain removable
        return value


def _text_default(value: Any, default: str = "") -> str:
    """Return a form-safe text value for legacy or partially corrupt options."""
    if value is None:
        return default
    if isinstance(value, str):
        return value
    try:
        return str(value)
    except (RecursionError, TypeError, ValueError, OverflowError):
        return default


def _multiline_list_default(value: Any) -> str:
    """Return stored string/list values as editable multiline text."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(item for item in value if isinstance(item, str))
    return ""


def _stored_entity_ids(value: Any) -> list[str]:
    """Return valid entity IDs from old list, tuple, or text storage shapes."""
    if isinstance(value, str):
        values = value.replace(",", "\n").splitlines()
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        return []

    entity_ids = []
    for entity_id in values:
        if not isinstance(entity_id, str):
            continue
        try:
            if normalized_entity_id := entity_id.strip():
                entity_ids.append(cv.entity_id(normalized_entity_id))
        except vol.Invalid:
            continue
    return list(dict.fromkeys(entity_ids))


def _boolean_default(value: Any, default: bool) -> bool:
    try:
        return cv.boolean(value)
    except vol.Invalid:
        return default


def _nonnegative_int_default(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, value)


def _positive_float_default(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) and value >= 1 else default


def _mapping_or_empty(value) -> dict[str, Any]:
    return _plain_options(value) if isinstance(value, Mapping) else {}


def _options_devices(options: dict[str, Any] | None) -> dict[str, Any]:
    return _mapping_or_empty((options or {}).get(ATTR_DEVICES, {}))


def _options_device_attributes(options: dict[str, Any] | None) -> dict[str, Any]:
    # Copy only the Device metadata subtree, not every stored entity.
    source = options if isinstance(options, Mapping) else {}
    return _mapping_or_empty(
        _plain_options(source.get(ATTR_DEVICE_ATTRIBUTES, {}), _depth=1),
    )


def _entity_list_or_empty(entities) -> list:
    return list(entities) if isinstance(entities, list) else []


def _set_device_attributes(
    options: dict[str, Any],
    device_key: str,
    device_config: dict[str, Any] | None,
    *,
    preserve_identity: bool = False,
) -> None:
    if device_config is None:
        return
    if not isinstance(options.get(ATTR_DEVICE_ATTRIBUTES), Mapping):
        options[ATTR_DEVICE_ATTRIBUTES] = {}
    device_attributes = options.setdefault(ATTR_DEVICE_ATTRIBUTES, {})
    existing = device_attributes.get(device_key)
    existing = _plain_options(existing) if isinstance(existing, Mapping) else {}
    submitted = _plain_options(device_config)
    merged = dict(existing)
    for key in _FORM_MANAGED_DEVICE_FIELDS | set(submitted):
        if preserve_identity and key in (ATTR_DEVICE_ID, CONF_NAME) and key in existing:
            continue
        old_value, new_value = existing.get(key), submitted.get(key)
        # Keep stored values the form displayed unchanged, including
        # malformed legacy values shown as blank; preserve unknown fields.
        if _displayed_device_value(key, old_value) == (new_value or ""):
            continue
        if new_value in (None, ""):
            merged.pop(key, None)
        else:
            merged[key] = new_value
    device_attributes[device_key] = merged


_FORM_MANAGED_DEVICE_FIELDS = frozenset({
    ATTR_DEVICE_ID, CONF_NAME, CONF_MANUFACTURER, CONF_MODEL, CONF_SW_VERSION,
    CONF_HW_VERSION, CONF_SERIAL_NUMBER, CONF_CONFIGURATION_URL,
    CONF_SUGGESTED_AREA, CONF_VIA_DEVICE_ID,
})


def _displayed_device_value(key: str, value: Any) -> str:
    if key == CONF_CONFIGURATION_URL:
        return configuration_url_or_none(value) or ""
    return value.strip() if isinstance(value, str) else ""


def _get_device_attributes(options: dict[str, Any], device_key: str) -> dict[str, Any]:
    device_attributes = _options_device_attributes(options)
    return _mapping_or_empty(device_attributes.get(device_key))


def _device_display_name(device_key: str, device: Mapping[str, Any]) -> str:
    """Return the editable display name without using it as Device identity."""
    return _text_default(device.get(CONF_NAME), _make_device_name(device_key))


def _existing_device_options(hass, options: dict[str, Any]) -> list[dict[str, str]]:
    """Return selectable virtual Devices, including the explicit new-Device choice."""
    device_options = [
        {
            "value": NEW_DEVICE_TARGET,
            # The frontend translates this using the user's display language.
            "label": "Create a new Device",
        }
    ]
    for device_key in _options_devices(options):
        device = _get_device_attributes(options, device_key)
        device_id = device.get(ATTR_DEVICE_ID, device_key)
        device_name = _device_display_name(device_key, device)
        device_options.append(
            {
                "value": device_key,
                "label": f"{device_name} ({device_id})",
            }
        )
    return device_options


def _managed_device_choices(options: dict[str, Any]) -> dict[str, str]:
    """Return Devices with entity counts for the standalone management screen."""
    choices = {}
    for device_key, entities in _options_devices(options).items():
        device = _get_device_attributes(options, device_key)
        device_id = device.get(ATTR_DEVICE_ID, device_key)
        device_name = _device_display_name(device_key, device)
        entity_count = len(_entity_list_or_empty(entities))
        choices[device_key] = f"{device_name} ({device_id}, {entity_count} entities)"
    return choices


def _select_device_schema(options: dict[str, Any]) -> vol.Schema:
    choices = _managed_device_choices(options)
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_MANAGED_DEVICE_NAME,
                    default=next(iter(choices), ""),
                ): vol.In(choices),
            }
        )
    )


def _regenerate_entity_ids_schema() -> vol.Schema:
    """Require an explicit acknowledgement before changing every entity ID."""
    return _complete_form_schema(
        vol.Schema({vol.Required(CONF_CONFIRM_REGENERATE_ENTITY_IDS): bool})
    )


def _regenerated_entity_id(platform: str, name: str, reserved: set[str]) -> str:
    """Generate a unique automatic ID without using an ID reserved by HA."""
    base = _default_virtual_entity_id(platform, name)
    if not base:
        raise InvalidEntityId
    candidate = base
    suffix = 2
    while candidate in reserved:
        object_id = base.split(".", 1)[1]
        suffix_text = f"_{suffix}"
        object_id = object_id[: MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH - len(suffix_text)]
        candidate = f"{platform}.{object_id.rstrip('_')}{suffix_text}"
        suffix += 1
    return candidate


def _regenerate_ui_entity_ids(hass: HomeAssistant, options: Mapping) -> dict[str, Any]:
    """Replace every valid configured ID with its name-derived automatic ID.

    Invalid legacy records are intentionally retained unchanged so this bulk
    maintenance operation never turns recoverable configuration into data loss.
    """
    next_options = _plain_options(options)
    own_ids = {
        entity_id
        for entity in _iter_option_entities(next_options)
        if (entity_id := _virtual_entity_id(entity))
    }
    reserved = {
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.entity_id not in own_ids
    }
    reserved.update(
        state.entity_id
        for state in hass.states.async_all()
        if state.entity_id not in own_ids
    )

    devices = next_options.get(ATTR_DEVICES, {})
    if not isinstance(devices, dict):
        return next_options
    for entities in devices.values():
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            platform = entity.get(CONF_PLATFORM)
            name = entity.get(CONF_NAME)
            if (
                platform not in VIRTUAL_ENTITY_DOMAINS
                or not isinstance(name, str)
                or not name.strip()
            ):
                continue
            entity_id = _regenerated_entity_id(platform, name.strip(), reserved)
            entity[ATTR_ENTITY_ID] = entity_id
            reserved.add(entity_id)
    return next_options


def _device_form_defaults(
    options: dict[str, Any],
    device_name: str,
) -> dict[str, Any]:
    """Return just the metadata fields that belong to a logical Device."""
    return _with_existing_device_defaults({}, options, device_name)


def _with_existing_device_defaults(
    defaults: dict[str, Any],
    options: dict[str, Any],
    device_name: str | None,
    hass: HomeAssistant | None = None,
    *, config_entry_id: str | None = None,
) -> dict[str, Any]:
    """Overlay an existing Device's stable identity onto entity-form defaults."""
    if not device_name or device_name == NEW_DEVICE_TARGET:
        return defaults
    if device_name not in _options_devices(options):
        return defaults
    device = _get_device_attributes(options, device_name)

    updated_defaults = dict(defaults)
    updated_defaults[CONF_DEVICE_NAME] = _device_display_name(device_name, device)
    updated_defaults[CONF_DEVICE_ID] = _text_default(
        device.get(ATTR_DEVICE_ID),
        device_name,
    )
    for config_field, form_field in (
        (CONF_MANUFACTURER, CONF_DEVICE_MANUFACTURER),
        (CONF_MODEL, CONF_DEVICE_MODEL),
        (CONF_SW_VERSION, CONF_DEVICE_SW_VERSION),
        (CONF_HW_VERSION, CONF_DEVICE_HW_VERSION),
        (CONF_SERIAL_NUMBER, CONF_DEVICE_SERIAL_NUMBER),
        (CONF_CONFIGURATION_URL, CONF_DEVICE_CONFIGURATION_URL),
        (CONF_SUGGESTED_AREA, CONF_DEVICE_SUGGESTED_AREA),
        (CONF_VIA_DEVICE_ID, CONF_DEVICE_VIA_DEVICE_ID),
    ):
        if config_field == CONF_CONFIGURATION_URL:
            # Runtime already ignores malformed legacy URLs. Do not copy one
            # into an add form and block adding an unrelated entity. Reusing
            # the Device keeps its persisted metadata unchanged.
            updated_defaults[form_field] = configuration_url_or_none(device.get(config_field)) or ""
        elif config_field == CONF_VIA_DEVICE_ID and hass is not None:
            parent = _text_default(device.get(config_field))
            updated_defaults[form_field] = parent if parent and valid_parent_device(
                hass, parent, updated_defaults[CONF_DEVICE_ID], config_entry_id=config_entry_id
            ) else ""
        else:
            updated_defaults[form_field] = _text_default(device.get(config_field))
    return updated_defaults


def _existing_device_key_for_id(
    options: dict[str, Any],
    device_config: dict[str, Any] | None,
) -> str | None:
    """Return the persisted key for an existing stable Device ID."""
    if not device_config:
        return None
    device_id = device_config.get(ATTR_DEVICE_ID)
    if not isinstance(device_id, str) or not device_id:
        return None
    for existing_device_name in _options_devices(options):
        existing_device = _get_device_attributes(options, existing_device_name)
        if existing_device.get(ATTR_DEVICE_ID, existing_device_name) == device_id:
            return existing_device_name
    return None


def _new_device_key(
    options: dict[str, Any],
    device_name: str,
    device_config: dict[str, Any] | None,
    allowed_key: str | None = None,
) -> str:
    """Use stable Device ID as the persisted key for newly written Devices."""
    if device_config:
        device_id = device_config.get(ATTR_DEVICE_ID)
        if isinstance(device_id, str) and device_id:
            devices = _options_devices(options)
            if device_id == allowed_key or device_id not in devices:
                return device_id
            # A malformed legacy group can already occupy the literal ID key
            # while declaring a different ID in its metadata. Keep both
            # recoverable without making the display name an identity fallback.
            base_key = json.dumps([ATTR_DEVICE_ID, device_id], separators=(",", ":"))
            candidate = base_key
            suffix = 2
            while candidate in devices:
                candidate = f"{base_key}:{suffix}"
                suffix += 1
            return candidate
    return device_name


def _append_ui_entity(
    options: dict[str, Any],
    device_name: str,
    entity: dict[str, Any],
    device_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    next_options = _plain_options(options or {})
    existing_device_key = _existing_device_key_for_id(
        next_options,
        device_config,
    )
    device_key = existing_device_key or _new_device_key(
        next_options, device_name, device_config
    )
    if not isinstance(next_options.get(ATTR_DEVICES), Mapping):
        next_options[ATTR_DEVICES] = {}
    devices = next_options.setdefault(ATTR_DEVICES, {})
    if not isinstance(devices.get(device_key), list):
        devices[device_key] = []
    devices[device_key].append(_ensure_entity_key(entity))
    # Adding to an existing Device keeps its identity and name; other shared
    # metadata the user changed in the form is persisted.
    _set_device_attributes(
        next_options, device_key, device_config,
        preserve_identity=existing_device_key is not None,
    )
    return next_options


def _replace_ui_entity(
    options: dict[str, Any],
    old_device_name: str,
    old_index: int,
    new_device_name: str,
    entity: dict[str, Any],
    device_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    next_options = _plain_options(options or {})
    existing_device_key = _existing_device_key_for_id(
        next_options,
        device_config,
    )
    reusing_existing_device = existing_device_key is not None
    new_device_key = existing_device_key or _new_device_key(
        next_options, new_device_name, device_config, old_device_name
    )
    if not isinstance(next_options.get(ATTR_DEVICES), Mapping):
        next_options[ATTR_DEVICES] = {}
    devices = next_options.setdefault(ATTR_DEVICES, {})
    old_entities = _entity_list_or_empty(devices.get(old_device_name))
    if old_index < 0 or old_index >= len(old_entities):
        raise InvalidEntitySelection
    old_record = old_entities[old_index]
    if (isinstance(old_record, Mapping)
            and old_record.get(CONF_PLATFORM) in ("sensor", "number")
            and entity.get(CONF_PLATFORM) == "air_quality"):
        raise AirQualityConversionRequiresNewEntity

    if old_device_name == new_device_key:
        old_entity = old_entities[old_index]
        if not isinstance(old_entity, Mapping):
            raise InvalidEntitySelection
        old_entity_key = old_entity.get(ATTR_ENTITY_KEY)
        old_entities[old_index] = _ensure_entity_key(entity, old_entity_key)
        devices[old_device_name] = old_entities
        if device_config and new_device_name != _device_display_name(
            old_device_name, _get_device_attributes(next_options, old_device_name)
        ):
            return _replace_ui_device(
                next_options, old_device_name, new_device_name, device_config
            )
        _set_device_attributes(next_options, new_device_key, device_config)
        return next_options

    old_entity = old_entities.pop(old_index)
    if not isinstance(old_entity, Mapping):
        raise InvalidEntitySelection
    if old_entities:
        devices[old_device_name] = old_entities
    else:
        devices.pop(old_device_name, None)
        device_attributes = _options_device_attributes(next_options)
        device_attributes.pop(old_device_name, None)
        next_options[ATTR_DEVICE_ATTRIBUTES] = device_attributes
    if not isinstance(devices.get(new_device_key), list):
        devices[new_device_key] = []
    devices[new_device_key].append(
        _ensure_entity_key(entity, old_entity.get(ATTR_ENTITY_KEY))
    )
    if not reusing_existing_device:
        _set_device_attributes(next_options, new_device_key, device_config)
    return next_options


def _replace_ui_device(
    options: dict[str, Any],
    old_device_name: str,
    new_device_name: str,
    device_config: dict[str, Any],
    hass=None,
) -> dict[str, Any]:
    """Update one Device's metadata and safely merge its entity group if needed."""
    next_options = _plain_options(options or {})
    if not isinstance(next_options.get(ATTR_DEVICES), Mapping):
        next_options[ATTR_DEVICES] = {}
    devices = next_options.setdefault(ATTR_DEVICES, {})
    old_entities = _entity_list_or_empty(devices.get(old_device_name))
    if old_device_name not in devices:
        raise InvalidEntitySelection

    new_device_name = _make_device_name(new_device_name).strip()
    if not new_device_name:
        raise MissingDeviceName
    # A matching stable ID represents the same physical Device even when the
    # requested display name is new. Do not overwrite its existing metadata.
    target_device_name = _new_device_key(
        next_options, new_device_name, device_config, old_device_name
    )
    new_device_id = device_config.get(ATTR_DEVICE_ID)
    if isinstance(new_device_id, str) and new_device_id:
        for existing_name in devices:
            if existing_name == old_device_name:
                continue
            existing = _get_device_attributes(next_options, existing_name)
            if existing.get(ATTR_DEVICE_ID, existing_name) == new_device_id:
                target_device_name = existing_name
                break

    device_attributes = _options_device_attributes(next_options)
    if target_device_name == old_device_name:
        devices[old_device_name] = old_entities
        _set_device_attributes(next_options, old_device_name, device_config)
        return next_options

    target_exists = target_device_name in devices
    target_entities = _entity_list_or_empty(devices.get(target_device_name))
    devices[target_device_name] = target_entities + old_entities
    devices.pop(old_device_name, None)
    device_attributes.pop(old_device_name, None)
    next_options[ATTR_DEVICE_ATTRIBUTES] = device_attributes
    if not target_exists:
        _set_device_attributes(next_options, target_device_name, device_config)
    return next_options


def _entity_key(device_name: str, index: int) -> str:
    return json.dumps([device_name, index], separators=(",", ":"))


def _entity_key_from_stable_key(entity_key: str) -> str:
    return json.dumps(["key", entity_key], separators=(",", ":"))


def _selection_key_for_entity(
    device_name: str,
    index: int,
    entity: Mapping,
    *,
    stable_key_is_unique: bool = True,
) -> str:
    entity_key = entity.get(ATTR_ENTITY_KEY)
    if stable_key_is_unique and isinstance(entity_key, str) and entity_key:
        return _entity_key_from_stable_key(entity_key)
    return _entity_key(device_name, index)


def _parse_entity_key(value: str) -> tuple[str, int]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as err:
        raise InvalidEntitySelection from err
    if (
        not isinstance(parsed, list)
        or len(parsed) != 2
        or not isinstance(parsed[0], str)
        or not isinstance(parsed[1], int)
        or isinstance(parsed[1], bool)
    ):
        raise InvalidEntitySelection
    return parsed[0], parsed[1]


def _find_entity_by_selection_key(
    options: dict[str, Any], value: str
) -> tuple[str, int]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        parsed = None

    if (
        isinstance(parsed, list)
        and len(parsed) == 2
        and parsed[0] == "key"
        and isinstance(parsed[1], str)
    ):
        wanted_key = parsed[1]
        devices = _options_devices(options)
        matches = []
        for device_name, entities in devices.items():
            for index, entity in enumerate(_entity_list_or_empty(entities)):
                if (
                    isinstance(entity, Mapping)
                    and entity.get(ATTR_ENTITY_KEY) == wanted_key
                ):
                    matches.append((device_name, index))
        if len(matches) == 1:
            return matches[0]
        raise InvalidEntitySelection

    return _parse_entity_key(value)


def _entity_choices(
    options: dict[str, Any],
    *,
    include_invalid: bool = False,
) -> dict[str, str]:
    devices = _options_devices(options)
    stable_key_counts: dict[str, int] = {}
    for entities in devices.values():
        for entity in _entity_list_or_empty(entities):
            if not isinstance(entity, Mapping):
                continue
            entity_key = entity.get(ATTR_ENTITY_KEY)
            if isinstance(entity_key, str) and entity_key:
                stable_key_counts[entity_key] = stable_key_counts.get(entity_key, 0) + 1

    choices = {}
    for device_name, entities in devices.items():
        device = _get_device_attributes(options, device_name)
        display_name = _device_display_name(device_name, device)
        for index, entity in enumerate(_entity_list_or_empty(entities)):
            if not isinstance(entity, Mapping):
                if include_invalid:
                    choices[_entity_key(device_name, index)] = (
                        f"{display_name} / #{index + 1} (!)"
                    )
                continue
            platform = entity.get(CONF_PLATFORM, DEFAULT_ENTITY_DOMAIN)
            name = entity.get(CONF_NAME, "Virtual Entity")
            entity_key = entity.get(ATTR_ENTITY_KEY)
            choices[
                _selection_key_for_entity(
                    device_name,
                    index,
                    entity,
                    stable_key_is_unique=(
                        isinstance(entity_key, str)
                        and stable_key_counts.get(entity_key) == 1
                    ),
                )
            ] = f"{name} ({_virtual_entity_id(entity) or platform}) · {display_name}"
    # Stored order keeps the preselected entity stable; selectors sort the labels.
    return choices


def _select_entity_schema(options: dict[str, Any], choices=None) -> vol.Schema:
    choices = _entity_choices(options) if choices is None else choices
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(
                    CONF_ENTITY_KEY,
                    default=next(iter(choices), ""),
                ): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=[{"value": key, "label": label} for key, label in choices.items()],
                    mode=selector.SelectSelectorMode.DROPDOWN, sort=True,
                )),
            }
        )
    )


def _copied_entity_id(hass, entity: Mapping, entity_name: str) -> str:
    """Return a unique, editable ID suggestion for a copied virtual entity."""
    platform = entity.get(CONF_PLATFORM)
    if platform not in VIRTUAL_ENTITY_DOMAINS:
        platform = DEFAULT_ENTITY_DOMAIN
    source_id = _virtual_entity_id(entity)
    if source_id is None:
        source_id = _default_virtual_entity_id(platform, entity_name)
    if not source_id:
        return ""
    object_id = source_id.split(".", 1)[1]
    base_object_id = (
        object_id[: MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH - 5].rstrip("_")
        + "_copy"
    )
    base = f"{platform}.{base_object_id}"
    # Config entries are the authoritative persisted collision set; registry
    # and current states also reserve IDs that do not belong to this entry.
    reserved = {
        entity_id
        for entry in hass.config_entries.async_entries(COMPONENT_DOMAIN)
        for configured_entity in _iter_option_entities(entry.options)
        if (entity_id := _virtual_entity_id(configured_entity))
    }
    reserved.update(entry.entity_id for entry in er.async_get(hass).entities.values())
    reserved.update(state.entity_id for state in hass.states.async_all())
    candidate = base
    suffix = 2
    while candidate in reserved:
        suffix_text = f"_{suffix}"
        object = base_object_id[
            : MAX_GENERATED_ENTITY_OBJECT_ID_LENGTH - len(suffix_text)
        ].rstrip("_")
        candidate = f"{platform}.{object}{suffix_text}"
        suffix += 1
    return candidate


def _delete_entities_schema(options: dict[str, Any], choices=None) -> vol.Schema:
    choices = _entity_choices(options, include_invalid=True) if choices is None else choices
    return _complete_form_schema(
        vol.Schema(
            {
                vol.Required(CONF_ENTITY_KEYS, default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            {"value": value, "label": label}
                            for value, label in choices.items()
                        ],
                        multiple=True,
                        sort=True,
                        mode=selector.SelectSelectorMode.LIST,
                    ),
                ),
            }
        )
    )


def _get_ui_entity(
    options: dict[str, Any], device_name: str, index: int
) -> dict[str, Any]:
    devices = _options_devices(options)
    entities = _entity_list_or_empty(devices.get(device_name))
    if index < 0 or index >= len(entities):
        raise InvalidEntitySelection
    if not isinstance(entities[index], Mapping):
        raise InvalidEntitySelection
    return entities[index]


def _delete_ui_entities(
    options: dict[str, Any], entity_keys: list[str]
) -> dict[str, Any]:
    lookup = _entity_selection_lookup(options)
    try:
        parsed_keys = [lookup[key] for key in (entity_keys or [])]
    except KeyError as err:
        raise InvalidEntitySelection from err
    if not parsed_keys:
        raise InvalidEntitySelection

    next_options = _plain_options(options or {})
    if not isinstance(next_options.get(ATTR_DEVICES), Mapping):
        next_options[ATTR_DEVICES] = {}
    devices = next_options.setdefault(ATTR_DEVICES, {})
    grouped_indexes: dict[str, set[int]] = {}
    for device_name, index in parsed_keys:
        entities = _entity_list_or_empty(devices.get(device_name))
        if index < 0 or index >= len(entities):
            raise InvalidEntitySelection
        grouped_indexes.setdefault(device_name, set()).add(index)

    for device_name, indexes in grouped_indexes.items():
        entities = _entity_list_or_empty(devices.get(device_name))
        for index in sorted(indexes, reverse=True):
            entities.pop(index)

        if entities:
            devices[device_name] = entities
        else:
            devices.pop(device_name, None)
            device_attributes = _options_device_attributes(next_options)
            device_attributes.pop(device_name, None)
            next_options[ATTR_DEVICE_ATTRIBUTES] = device_attributes

    return next_options


def _entity_selection_lookup(options):
    """Resolve a batch against one consistent options traversal."""
    devices = _options_devices(options)
    stable = {}
    lookup = {}
    for device, entities in devices.items():
        for index, entity in enumerate(_entity_list_or_empty(entities)):
            position = (device, index)
            lookup[_entity_key(device, index)] = position
            if isinstance(entity, Mapping):
                key = entity.get(ATTR_ENTITY_KEY)
                if isinstance(key, str) and key:
                    stable.setdefault(key, []).append(position)
    for key, positions in stable.items():
        if len(positions) == 1:
            lookup[_entity_key_from_stable_key(key)] = positions[0]
    return lookup


def _delete_ui_device(options: dict[str, Any], device_name: str) -> dict[str, Any]:
    """Delete one Device and every entity or malformed item assigned to it."""
    next_options = _plain_options(options or {})
    if not isinstance(next_options.get(ATTR_DEVICES), Mapping):
        raise InvalidEntitySelection
    devices = next_options[ATTR_DEVICES]
    if not isinstance(device_name, str) or device_name not in devices:
        raise InvalidEntitySelection

    devices.pop(device_name, None)
    device_attributes = _options_device_attributes(next_options)
    device_attributes.pop(device_name, None)
    next_options[ATTR_DEVICE_ATTRIBUTES] = device_attributes
    return next_options


def _json_default(value) -> str:
    """Serialize an editable structured value as YAML.

    The legacy function name and form-field keys remain stable so existing
    config entries and in-progress flows continue to round-trip.
    """
    if not value:
        return ""
    # ``json.dumps`` accepts several str-like Home Assistant enum classes as
    # mapping keys without converting their concrete Python type.  PyYAML's
    # SafeDumper then rejects those keys.  A JSON round trip is intentional:
    # it guarantees that the value handed to YAML consists only of plain JSON
    # primitives, including for enum implementations from newer HA versions.
    serialized_value = json.loads(
        json.dumps(_json_safe(_plain_options(value)), allow_nan=False)
    )
    return yaml.safe_dump(
        serialized_value,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    ).strip()


def _yaml_editor_default(value: Any) -> Any:
    """Return native data for Home Assistant's editable YAML object selector."""
    if value in (None, ""):
        return {}
    if isinstance(value, str):
        try:
            return _parse_yaml_value(value, "yaml_editor")
        except InvalidJson:
            # Damaged legacy text must remain visible and removable. Keeping it
            # as text lets the user repair it without blocking the whole entry.
            return value
    return _plain_options(value)


def _yaml_text_editor_default(value: Any) -> str:
    """Return a visible YAML textarea value for structured form fields."""
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        try:
            return _json_default(_parse_yaml_value(value, "yaml_editor"))
        except InvalidJson:
            # Keep malformed legacy text visible so it can be repaired.
            return value
    return _json_default(value)


def _json_safe(value, _seen=None, _depth=0):
    """Return a value that can be displayed and saved as Home Assistant JSON."""
    if _depth > 100:
        return None
    if isinstance(value, Enum):
        return _json_safe(value.value, _seen, _depth + 1)
    # Some integration state attributes expose enum-like values that inherit
    # from ``str`` and therefore pass json.dumps unchanged. Normalize those
    # values before YAML serialization as well.
    enum_value = getattr(value, "value", None)
    if enum_value is not None and type(value) is not type(enum_value):
        return _json_safe(enum_value, _seen, _depth + 1)

    # Do not use a successful json.dumps() call as a shortcut for containers.
    # ``StrEnum`` values are accepted by json as both values *and mapping keys*,
    # but PyYAML's SafeDumper does not know how to represent the enum subclass.
    # Recursively normalizing containers keeps YAML form defaults safe for
    # attributes returned by Home Assistant platforms (notably vacuum).
    if _seen is None:
        _seen = set()
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            result = {}
            for key, item in value.items():
                safe_key = _json_safe(key, _seen, _depth + 1)
                if safe_key is None:
                    continue
                if not isinstance(safe_key, str):
                    try:
                        safe_key = str(safe_key)
                    except (TypeError, ValueError, OverflowError):
                        continue
                result[safe_key] = _json_safe(item, _seen, _depth + 1)
            return result
        finally:
            _seen.remove(identity)
    if isinstance(value, (list, tuple, set, frozenset)):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            return [_json_safe(item, _seen, _depth + 1) for item in value]
        finally:
            _seen.remove(identity)
    try:
        json.dumps(value, allow_nan=False)
        json_bytes(value)
        return value
    except (TypeError, ValueError, OverflowError, RecursionError):
        if isinstance(value, int) and not isinstance(value, bool):
            return None
        try:
            return str(value)
        except (TypeError, ValueError, OverflowError):
            return None


def _fallback_entity_name(entity_id: str) -> str:
    object_id = entity_id.split(".", 1)[1]
    return object_id.replace("_", " ").title()


def _normalize_reference_entity_ids(value: Any) -> list[str]:
    """Normalize source-picker values without leaking Python type errors."""
    if value is None:
        return []
    if isinstance(value, str):
        if not value:
            return []
        values = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        if not value:
            return []
        values = list(value)
        if isinstance(value, (set, frozenset)):
            values.sort(key=lambda item: str(item))
    else:
        raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID)

    entity_ids = []
    for entity_id in values:
        if not isinstance(entity_id, str):
            raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID)
        try:
            entity_ids.append(cv.entity_id(entity_id.strip()))
        except vol.Invalid as err:
            raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID) from err
    return list(dict.fromkeys(entity_ids))


def _validate_mergeable_source_entities(
    entity_ids: list[str],
    field_name: str,
) -> None:
    """Reject binary media sources where a multi-source helper is undefined."""
    if len(entity_ids) > 1 and any(
        entity_id.split(".", 1)[0] in NON_MERGEABLE_SOURCE_DOMAINS
        for entity_id in entity_ids
    ):
        raise InvalidEntityReference(field_name)


def _source_variable_name(entity_id: str, existing: set[str]) -> str:
    object_id = entity_id.split(".", 1)[1]
    variable_name = slugify(object_id) or "source"
    if (
        variable_name[0].isdigit()
        or variable_name.casefold()
        in JINJA_RESERVED_VARIABLE_NAMES | JINJA_CONTEXT_VARIABLE_NAMES
    ):
        variable_name = f"source_{variable_name}"

    candidate = variable_name
    index = 2
    while candidate in existing:
        candidate = f"{variable_name}_{index}"
        index += 1
    existing.add(candidate)
    return candidate


def _source_state_is_boolean(entity_id: str, state) -> bool:
    domain = entity_id.split(".", 1)[0]
    if domain in BOOLEAN_SOURCE_DOMAINS:
        return True
    if domain in NUMBER_SOURCE_DOMAINS:
        return False
    value = str(state.state).lower()
    if value in {"0", "1"}:
        return False
    return value in BOOLEAN_TRUE_STATES | BOOLEAN_FALSE_STATES


def _source_state_is_true(state) -> bool:
    return str(state.state).lower() in BOOLEAN_TRUE_STATES


def _presence_or_motion_device_class(entity_ids: list[str], states: list) -> str | None:
    """Return the virtual class when every source is a motion/presence sensor."""
    if not all(entity_id.startswith("binary_sensor.") for entity_id in entity_ids):
        return None
    device_classes = {
        str(state.attributes.get("device_class", "")).lower() for state in states
    }
    if not device_classes or not device_classes <= PRESENCE_MOTION_DEVICE_CLASSES:
        return None
    return "motion" if "motion" in device_classes else "presence"


def _safety_boolean_sources(entity_ids: list[str], states: list) -> bool:
    """Return true for alarm-like binary sensors where any active source wins."""
    if not all(entity_id.startswith("binary_sensor.") for entity_id in entity_ids):
        return False
    device_classes = {
        str(state.attributes.get("device_class", "")).lower() for state in states
    }
    return bool(device_classes) and device_classes <= SAFETY_BOOLEAN_DEVICE_CLASSES


def _safety_boolean_helper_template(variable_names: list[str]) -> str:
    """Build an OR helper for leak, smoke, gas, and other alarm sensors."""
    active_checks = ", ".join(
        f"(({variable_name} | lower) in {sorted(BOOLEAN_TRUE_STATES)!r})"
        for variable_name in variable_names
    )
    return "{{ ( [" + active_checks + "] | select | list | count ) > 0 }}"


def _binary_detection_helper_template(variable_names: list[str], logic: str) -> str:
    """Build the configurable stateless binary-sensor aggregation helper."""
    active_checks = ", ".join(
        f"(({name} | lower) in {sorted(BOOLEAN_TRUE_STATES)!r})"
        for name in variable_names
    )
    count = "(active | count)"
    condition = {
        "any_active": count + " > 0",
        "all_active": count + " == " + str(len(variable_names)),
        "one_third": count + " * 3 >= " + str(len(variable_names)),
        "two_thirds": count + " * 3 >= " + str(len(variable_names) * 2),
    }.get(logic, count + " > " + str(len(variable_names)) + " / 2")
    return "{% set active = [" + active_checks + "] | select | list %}{{ " + condition + " }}"


def _presence_motion_helper_template(
    entity_ids: list[str],
    variable_names: list[str],
    device_class: str,
    motion_hold_seconds: int = PRESENCE_MOTION_CLEAR_DELAY_SECONDS,
    detection_logic: str = "majority",
) -> str:
    """Build a majority helper, with a configurable clear delay for motion only."""
    active_checks = ", ".join(
        f"(({variable_name} | lower) in {sorted(BOOLEAN_TRUE_STATES)!r})"
        for variable_name in variable_names
    )
    active_count = "(active | count)"
    active_condition = {
        "any_active": active_count + " > 0",
        "all_active": active_count + " == " + str(len(variable_names)),
        "one_third": active_count + " * 3 >= " + str(len(variable_names)),
        "two_thirds": active_count + " * 3 >= " + str(len(variable_names) * 2),
    }.get(detection_logic, active_count + " > " + str(len(variable_names)) + " / 2")
    majority = (
        "{% set active = [" + active_checks + "] | select | list %}"
        "{% if " + active_condition + " %}true"
    )
    if device_class == "presence":
        return majority + "{% else %}false{% endif %}"

    off_checks = ", ".join(
        f"(({variable_name} | lower) == 'off')" for variable_name in variable_names
    )
    last_changed_values = ", ".join(
        "(as_timestamp(states["
        + repr(entity_id)
        + "].last_changed) if states["
        + repr(entity_id)
        + "] is not none else as_timestamp(now()))"
        for entity_id in entity_ids
    )
    return (
        "{% set active = [" + active_checks + "] | select | list %}"
        "{% set all_off = (["
        + off_checks
        + "] | select | list | count) == "
        + str(len(variable_names))
        + " %}"
        "{% set all_off_since = [" + last_changed_values + "] | max %}"
        "{% if " + active_condition + " %}true"
        "{% elif this is not none and this.state == 'on' and "
        "((active | count) > 0 or not all_off or "
        "(as_timestamp(now()) - all_off_since) < "
        + str(motion_hold_seconds)
        + ") %}true"
        "{% else %}false{% endif %}"
    )


def _motion_hold_minutes_default(defaults: Mapping) -> int:
    """Recover the generated motion helper's delay for a reopened form."""
    configured = defaults.get(CONF_MOTION_HOLD_MINUTES)
    if not isinstance(configured, bool):
        try:
            configured = detection_minutes(configured)
        except (TypeError, ValueError, OverflowError, vol.Invalid):
            configured = None
        if configured is not None and 0 <= configured <= MOTION_HOLD_MINUTES_MAX:
            return configured
    template = _text_default(defaults.get(CONF_VALUE_TEMPLATE))
    match = re.search(r"\) < (\d+)\s*\) %\}true", template)
    if match and len(match.group(1)) <= 6:
        seconds = int(match.group(1))
        if 0 <= seconds <= MOTION_HOLD_MINUTES_MAX * 60 and seconds % 60 == 0:
            return seconds // 60
    return PRESENCE_MOTION_CLEAR_DELAY_SECONDS // 60


def _source_state_is_number(entity_id: str, state) -> bool:
    domain = entity_id.split(".", 1)[0]
    if domain in BOOLEAN_SOURCE_DOMAINS:
        return False
    if domain in NUMBER_SOURCE_DOMAINS:
        return True
    try:
        value = float(state.state)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(value)


def _source_is_presence_distance(entity_id: str, state) -> bool:
    """Recognize ESPresense/BLE distance sensors without matching arbitrary numbers."""
    if not entity_id.startswith("sensor.") or not _source_state_is_number(
        entity_id, state
    ):
        return False
    object_id = entity_id.split(".", 1)[1].casefold()
    device_class = str(state.attributes.get("device_class", "")).casefold()
    unit = str(state.attributes.get(CONF_UNIT_OF_MEASUREMENT, "")).casefold()
    return (
        device_class == "distance"
        or "distance" in object_id
        or ("espresense" in object_id and unit in {"m", "cm", "mm", "ft"})
    )


def _source_state_as_float(state) -> float | None:
    try:
        value = float(state.state)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _average_known_states(states: list) -> str:
    values = []
    for state in states:
        if not _source_state_is_known(state):
            continue
        value = _source_state_as_float(state)
        if value is not None:
            values.append(value)
    values = _filtered_numeric_values(values)
    return str(sum(values) / len(values)) if values else "unknown"


def _filtered_numeric_values(values: list[float]) -> list[float]:
    """Drop positive numeric spikes using a median-relative threshold."""
    if len(values) < 3:
        return values
    ordered = sorted(values)
    middle = len(ordered) // 2
    reference = (
        ordered[middle]
        if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / 2
    )
    if reference <= 0:
        return values
    return [
        value
        for value in values
        if value <= 0 or value <= reference * NUMERIC_OUTLIER_THRESHOLD
    ]


def _robust_average_helper_template(
    expressions: list[str], empty_value: str = "none", *, _legacy_helpers: bool = False
) -> str:
    """Build a numeric average helper that ignores invalid values and spikes."""
    return (
        f"{{% set threshold = {NUMERIC_OUTLIER_THRESHOLD} %}}"
        "{% set ns = namespace(values=[]) %}"
        "{% for raw_value in ["
        + ", ".join(expressions)
        + "] %}{% set value = raw_value | float(none) %}"
        "{% if raw_value | is_number and value is not none %}"
        "{% set ns.values = ns.values + [value] %}"
        "{% endif %}{% endfor %}"
        "{% set ordered = ns.values | sort %}"
        "{% set count = ordered | count %}"
        "{% if count >= 3 %}"
        "{% set middle = count // 2 %}"
        "{% set median = ordered[middle] if count % 2 else "
        "(ordered[middle - 1] + ordered[middle]) / 2 %}"
        + ("{% elif count == 2 %}{% set median = ordered[0] %}" if _legacy_helpers else "")
        + "{% else %}{% set median = none %}{% endif %}"
        "{% set kept = namespace(values=[]) %}"
        "{% for value in ordered %}"
        "{% if median is none or median <= 0 or value <= 0 or "
        "value <= median * threshold %}"
        "{% set kept.values = kept.values + [value] %}"
        "{% endif %}{% endfor %}"
        "{{ (kept.values | average) if kept.values else " + empty_value + " }}"
    )


def _all_source_domains(entity_ids: list[str], domains: set[str]) -> bool:
    return all(entity_id.split(".", 1)[0] in domains for entity_id in entity_ids)


def _source_state_is_known(state) -> bool:
    return str(state.state).lower() not in UNKNOWN_STATES


def _first_known_state(states: list, default: str = "unknown") -> str:
    for state in states:
        if _source_state_is_known(state):
            return str(state.state)
    return default


def _latest_state(states: list) -> str:
    values = [str(state.state) for state in states if _source_state_is_known(state)]
    return max(values) if values else "unknown"


def _latest_datetime_state(states: list) -> str:
    """Return the original value with the latest timezone-aware instant."""
    candidates = []
    for state in states:
        if not _source_state_is_known(state):
            continue
        value = str(state.state)
        parsed = dt_util.parse_datetime(value)
        if parsed is not None:
            candidates.append((parsed.timestamp(), value))
    return max(candidates)[1] if candidates else _latest_state(states)


def _latest_datetime_helper_template(
    variable_names: list[str],
    empty_value: str = "'unknown'",
) -> str:
    """Build a timezone-correct helper while preserving the selected source text."""
    return (
        "{% set ns = namespace(value=" + empty_value + ", timestamp=none) %}"
        "{% for value in [" + ", ".join(variable_names) + "] %}"
        "{% if value not in ['unknown', 'unavailable', 'none', '', none] %}"
        "{% set timestamp = as_timestamp(value, none) %}"
        "{% if timestamp is not none and "
        "(ns.timestamp is none or timestamp > ns.timestamp) %}"
        "{% set ns.timestamp = timestamp %}{% set ns.value = value %}"
        "{% endif %}{% endif %}{% endfor %}{{ ns.value }}"
    )


def _location_state(states: list) -> str:
    return "home" if all(str(state.state) == "home" for state in states) else "not_home"


def _reference_states(hass, entity_ids: list[str]) -> list:
    states = []
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        if state is None:
            raise InvalidEntityReference(CONF_REFERENCE_ENTITY_ID)
        states.append(state)
    return states


def _device_name_for_source_entity(hass, entity_id: str) -> str:
    entity_entry = er.async_get(hass).async_get(entity_id)
    if entity_entry is None or entity_entry.device_id is None:
        return "Virtual Device"

    device_entry = dr.async_get(hass).async_get(entity_entry.device_id)
    if device_entry is None:
        return "Virtual Device"
    return device_entry.name_by_user or device_entry.name or "Virtual Device"


def _source_metadata_unit(state) -> str | None:
    """Ignore unusable metadata; accept explicit unit suffixes in source names."""
    if state.state in {"unknown", "unavailable"}:
        return None
    unit = aq_options.normalize_unit(state.attributes.get("native_unit_of_measurement") or state.attributes.get("unit_of_measurement"))
    if unit and unit.lower() not in {"none", "null", "unknown", "unavailable"}:
        return unit
    # Missing units are not inferred from quantity alone (temperature may be
    # Celsius or Fahrenheit). Only an explicit suffix is unambiguous.
    name = str(state.attributes.get(ATTR_FRIENDLY_NAME) or "")
    units = {unit for values in DEVICE_CLASS_UNITS.values() for unit in values if unit}
    for candidate in sorted(units, key=lambda value: (-len(value), value)):
        if re.search(r"(?:\s|\(|\[)" + re.escape(candidate) + r"[)\]]?\s*$", name):
            return candidate
    return None


def _source_metadata_template(entity_ids, attribute, fallback=None, *, require_unit=False):
    """Select live usable metadata without letting missing members win."""
    return (
        "{% set ns = namespace(value=none) %}{% for entity_id in "
        + repr(entity_ids)
        + " %}{% set value = state_attr(entity_id, " + repr(attribute) + ") %}"
        + ("{% set value = state_attr(entity_id, 'native_unit_of_measurement') or value %}" if attribute == "unit_of_measurement" else "")
        + "{% set unit = state_attr(entity_id, 'unit_of_measurement') %}"
        + "{% if ns.value is none and states(entity_id) not in ['unknown', 'unavailable']"
        + (" and unit is string and unit | trim | lower not in ['', 'none', 'null', 'unknown', 'unavailable']" if require_unit else "")
        + " and value is string and value | trim | lower not in ['', 'none', 'null', 'unknown', 'unavailable'] %}"
        + "{% set ns.value = value | trim %}{% endif %}{% endfor %}"
        + "{{ ns.value if ns.value is not none else " + (repr(fallback) if fallback is not None else "none") + " }}"
    )


def _source_icon(hass, entity_id: str, state) -> str | None:
    """Return the current source icon, with registry metadata as a fallback."""
    candidates = [state.attributes.get(CONF_ICON)]
    if entity_entry := er.async_get(hass).async_get(entity_id):
        # A user-selected registry icon is what Home Assistant displays; the
        # integration-provided original icon is the next best static fallback.
        candidates.extend((entity_entry.icon, entity_entry.original_icon))
    return next(
        (icon.strip() for icon in candidates if isinstance(icon, str) and icon.strip()),
        None,
    )


_VENTILATION_NAME_PATTERN = re.compile(
    r"air[ _-]?(?:vent|ventilator)|ventilat(?:ion|or)|vent\b|"
    r"hvac|환기|공조",
    re.IGNORECASE,
)


def _stateful_icon_helper_template(entity_ids: list[str], platform: str) -> str | None:
    """Offer editable state branches for sources without an explicit icon."""
    profiles = {
        "light": ("on", "mdi:lightbulb", "mdi:lightbulb-off"),
        "switch": ("on", "mdi:toggle-switch", "mdi:toggle-switch-off"),
        "fan": ("on", "mdi:fan", "mdi:fan-off"),
        "lock": ("locked", "mdi:lock", "mdi:lock-open"),
        "cover": ("closed", "mdi:window-shutter", "mdi:window-shutter-open"),
        "media_player": ("playing", "mdi:play-circle", "mdi:pause-circle"),
    }
    if platform not in profiles or not entity_ids:
        return None
    if any(entity_id.split(".", 1)[0] != platform for entity_id in entity_ids):
        return None
    state, active, inactive = profiles[platform]
    # Match the boolean helper's AND semantics; include offline sources so
    # their recovery is observed without regenerating the configuration.
    condition = " and ".join(f"is_state({entity_id!r}, {state!r})" for entity_id in entity_ids)
    unavailable = " or ".join(
        f"states({entity_id!r}) in ['unknown', 'unavailable']" for entity_id in entity_ids
    )
    return (
        f"{{% if {unavailable} %}}\n  mdi:help-circle-outline\n"
        f"{{% elif {condition} %}}\n  {active}\n"
        f"{{% else %}}\n  {inactive}\n{{% endif %}}"
    )


def _named_icon_helper_template(
    entity_ids: list[str], states: list, entity_name: str
) -> tuple[str, str] | None:
    """Build a stateful icon helper when compatible live sources imply one.

    Source-provided icon attributes are useful, but many integrations do not
    expose one.  In that case a name such as "Air Ventilator" is a stronger,
    portable signal.  Only use sources whose state is currently known while
    choosing the profile: an offline entity must neither select a type nor
    make an otherwise compatible collection ambiguous.
    """
    profiles: list[tuple[str, str, str]] = []
    for entity_id, state in zip(entity_ids, states, strict=True):
        if not _source_state_is_known(state):
            continue
        domain = entity_id.split(".", 1)[0]
        source_name = " ".join(
            (
                entity_name,
                entity_id,
                str(state.attributes.get(ATTR_FRIENDLY_NAME) or ""),
            )
        )
        # A fan or switch can represent ventilation, but its state contract is
        # not interchangeable with arbitrary entity types.
        if domain in {"fan", "switch"} and _VENTILATION_NAME_PATTERN.search(source_name):
            profiles.append((domain, "mdi:hvac", "mdi:hvac-off"))

    live_source_count = sum(_source_state_is_known(state) for state in states)
    if (
        not profiles
        or len(profiles) != live_source_count
        or len({profile[0] for profile in profiles}) != 1
    ):
        return None

    _, active_icon, inactive_icon = profiles[0]
    active_sources = [
        entity_id
        for entity_id, state in zip(entity_ids, states, strict=True)
        if _source_state_is_known(state)
    ]
    condition = " or ".join(
        f"is_state({entity_id!r}, 'on')" for entity_id in active_sources
    )
    return (
        active_icon,
        f"{{{{ {active_icon!r} if {condition} else {inactive_icon!r} }}}}",
    )


def _combined_device_name(hass, entity_ids: list[str]) -> str:
    device_names = {
        _device_name_for_source_entity(hass, entity_id) for entity_id in entity_ids
    }
    if len(device_names) == 1:
        return next(iter(device_names))
    return "Virtual Device"


def _combined_entity_name(states: list) -> str:
    names = [
        state.attributes.get(ATTR_FRIENDLY_NAME)
        or _fallback_entity_name(state.entity_id)
        for state in states
    ]
    if len(names) == 1:
        return _shorten_generated_text(str(names[0]), MAX_GENERATED_ENTITY_NAME_LENGTH)

    combined_name = f"Combined {names[0]}"
    if len(names) > 1:
        combined_name = f"{combined_name} + {len(names) - 1} more"
    return _shorten_generated_text(combined_name, MAX_GENERATED_ENTITY_NAME_LENGTH)


def _air_quality_source_expression(entity_id: str) -> str:
    """Read live category attributes and ignore unavailable source snapshots."""
    attribute = f"state_attr({entity_id!r}, 'air_quality')"
    state = f"states({entity_id!r})"
    return (
        f"(({attribute} if {attribute} is not none else {state}) "
        f"if {state} not in ['unknown', 'unavailable'] else 'unknown')"
    )


def _native_source_template(
    entity_id: str,
    state,
    property_name: str,
    platform: str | None = None,
    use_fallback: bool = True,
) -> str:
    """Build a native-property helper from a source state when possible."""
    attributes = state.attributes
    source_platform = entity_id.split(".", 1)[0]
    platform = platform or source_platform
    if (
        (platform, property_name) in NATIVE_TEMPLATE_MODE_PROPERTIES
        or property_name in NATIVE_TEMPLATE_MODE_LIST_PROPERTIES
    ):
        # Mode names are opaque service values, including the valid preset
        # "none". Offline sources may retain stale mode attributes.
        value = f"state_attr({entity_id!r}, {property_name!r})"
        fallback = "[]" if property_name in NATIVE_TEMPLATE_MODE_LIST_PROPERTIES else "none"
        return (
            "{{ " + value + f" if states({entity_id!r}) not in ['unknown', 'unavailable'] "
            + "and " + value + " is not none else " + fallback + " }}"
        )
    if platform == "media_player" and property_name not in {
        "supported_features", "source_list", "sound_mode_list", "group_members",
    }:
        return _media_player_priority_template(property_name, [entity_id])
    if platform in {"climate", "humidifier"} and property_name in {
        "current_humidity", "hvac_action" if platform == "climate" else "action",
    }:
        # Measurements and activity are live telemetry. A creation-time
        # snapshot must not survive missing attributes or a disconnected source.
        value = f"state_attr({entity_id!r}, {property_name!r})"
        available = f"states({entity_id!r}) not in ['unknown', 'unavailable']"
        if property_name == "current_humidity":
            return (
                "{{ (" + value + " | float) if " + available
                + " and " + value + " is not boolean and is_number(" + value
                + ") and 0 <= (" + value + " | float) <= 100 else none }}"
            )
        return "{{ " + value + " if " + available + " else none }}"
    if property_name == "native_unit_of_measurement":
        return _source_metadata_template(
            [entity_id], "unit_of_measurement", _source_metadata_unit(state),
        )
    if platform == "media_player" and property_name == "supported_features":
        features = (
            f"state_attr({entity_id!r}, 'supported_features') | int("
            f"{MATTERBRIDGE_MEDIA_PLAYER_FEATURE_MASK})"
        )
        choice_mask = str(MATTERBRIDGE_MEDIA_PLAYER_FEATURE_MASK)
        for catalog, feature in (
            ("source_list", MediaPlayerEntityFeature.SELECT_SOURCE),
            ("sound_mode_list", MediaPlayerEntityFeature.SELECT_SOUND_MODE),
        ):
            modes = f"state_attr({entity_id!r}, {catalog!r})"
            choice_mask = (
                f"({choice_mask} | bitwise_or({int(feature)} if "
                f"{modes} is sequence and {modes} is not string and {modes} is not mapping "
                f"and {modes} else 0))"
            )
        return (
            "{{ ("
            + features
            + ") | bitwise_and(" + choice_mask + ") }}"
        )
    if platform == "air_quality" and property_name == "unit_of_measurement":
        # Overall quality is categorical; never copy a source concentration
        # (or a malformed volume unit) onto the category itself.
        return "{{ none }}"
    if platform == "camera" and source_platform == "image":
        # A map timestamp is not camera power, and copying a source's file
        # attribute would bypass image conversion and the generated MJPEG feed.
        if property_name == "is_on":
            return "{{ true }}"
        if property_name in {"image_path", "stream_source"}:
            return "{{ none }}"
        if property_name == "supported_features":
            return "{{ 1 }}"
    if property_name == "air_quality":
        # Legacy Home Assistant air-quality entities expose PM2.5 as their
        # state, while Matter requires an overall categorical value. Prefer a
        # dedicated source attribute when present, otherwise the state, but
        # never pass a concentration through as a Matter quality enum.
        source_value = _air_quality_source_expression(entity_id)
        return (
            "{% set value = ("
            + source_value
            + " | string | trim | lower | replace('-', '_') | replace(' ', '_')) %}"
            "{{ value if value in ['unknown', 'good', 'fair', 'moderate', "
            "'poor', 'very_poor', 'extremely_poor'] else 'unknown' }}"
        )
    if platform == "air_quality" and property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES:
        # Missing concentrations are unknown, never a fabricated clean-air zero.
        classes = aq_options.NATIVE_MEASUREMENT_CLASSES
        if source_platform in ("sensor", "number") and property_name in classes:
            # Class metadata can disappear or change after helper creation.
            # Evaluate it live, including recovery from a missing snapshot.
            matches = (
                f"state_attr({entity_id!r}, 'device_class') == "
                f"{classes[property_name]!r}"
            )
            read = (
                f"(states({entity_id!r}) if {matches} else "
                f"state_attr({entity_id!r}, {property_name!r}))"
            )
            # Canonical legacy concentration attributes use μg/m³. Accept
            # only compatible mass units; ppm needs gas-specific assumptions.
            if property_name != "air_quality_index":
                factor = (
                    "{'μg/m³': 1, 'mg/m³': 1000}.get("
                    + aq_options.source_unit_expression(repr(entity_id)) + ")"
                )
            else:
                factor = "(1 if " + aq_options.source_unit_expression(repr(entity_id)) + " in ['', 'AQI'] else none)"
            # Exact named attributes already use the native canonical unit;
            # their unit must not be inferred from an unrelated primary state.
            factor = f"(({factor}) if {matches} else 1)"
        else:
            read = f"state_attr({entity_id!r}, {property_name!r})"
            factor = "1"
        number = f"(({read} | float) * ({factor}))"
        return (
            "{{ " + number + " if states(" + repr(entity_id)
            + ") not in ['unknown', 'unavailable'] and " + read
            + " is not boolean and is_number(" + read + ") and (" + factor
            + ") is not none and is_number(" + number + ") and " + number
            + " >= 0 else none }}"
        )
    attribute_name = property_name
    if attribute_name not in attributes:
        attribute_name = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(property_name, "")
    if attribute_name and attribute_name in attributes:
        expression = f"state_attr({entity_id!r}, {attribute_name!r})"
        if use_fallback and property_name in NATIVE_TEMPLATE_DATETIME_PROPERTIES:
            return _latest_datetime_helper_template([expression], "none")
        source_value = attributes.get(attribute_name)
        fallback = None
        if (
            source_value is not None
            and attribute_name not in TRANSIENT_SOURCE_ATTRIBUTE_NAMES
        ):
            fallback = _native_source_snapshot_fallback(
                platform or source_platform,
                property_name,
                source_value,
            )
        if fallback is None:
            fallback = _native_source_helper_default(
                platform or source_platform,
                property_name,
            )
        if use_fallback and fallback is not None:
            return (
                "{{ "
                + expression
                + " if "
                + expression
                + " is not none else "
                + repr(_plain_options(fallback))
                + " }}"
            )
        return f"{{{{ {expression} }}}}"

    if source_platform == "calendar" and property_name == "event":
        return (
            "{{ {"
            f"'summary': state_attr({entity_id!r}, 'message'), "
            f"'start': state_attr({entity_id!r}, 'start_time'), "
            f"'end': state_attr({entity_id!r}, 'end_time'), "
            f"'all_day': state_attr({entity_id!r}, 'all_day'), "
            f"'location': state_attr({entity_id!r}, 'location'), "
            f"'description': state_attr({entity_id!r}, 'description')"
            "} }}"
        )
    if source_platform == "event" and property_name == "event_attributes":
        return (
            "{{ states["
            + repr(entity_id)
            + "].attributes if states["
            + repr(entity_id)
            + "] else {} }}"
        )

    if property_name == "source_entity":
        return f"{{{{ {entity_id!r} }}}}"
    if property_name in NATIVE_TEMPLATE_STATE_PROPERTIES:
        expression = f"states({entity_id!r})"
        if use_fallback and property_name in NATIVE_TEMPLATE_DATETIME_PROPERTIES:
            return _latest_datetime_helper_template([expression], "none")
        return f"{{{{ {expression} }}}}"
    if property_name == "is_on":
        return (
            f"{{{{ states({entity_id!r}) not in ['off', 'unknown', 'unavailable'] }}}}"
        )
    if state_values := NATIVE_TEMPLATE_BOOLEAN_STATE_VALUES.get(property_name):
        return f"{{{{ states({entity_id!r}) in {sorted(state_values)!r} }}}}"
    if mask := NATIVE_TEMPLATE_SUPPORTED_FEATURE_MASKS.get(
        (source_platform, property_name)
    ):
        features = f"(state_attr({entity_id!r}, 'supported_features') | int(0))"
        return f"{{{{ (({features} // {mask}) % 2) == 1 }}}}"
    if property_name == "reports_position":
        return f"{{{{ state_attr({entity_id!r}, 'current_position') is number }}}}"
    if source_platform == "fan" and property_name == "percentage":
        return _fan_reported_percentage_prefix(entity_id) + "{{ reported }}"
    if source_platform == "fan" and property_name == "speed_count":
        percentage_step = f"state_attr({entity_id!r}, 'percentage_step') | float(0)"
        fallback = _native_source_helper_default(
            platform or source_platform,
            property_name,
        )
        fallback_expression = repr(_plain_options(fallback)) if use_fallback else "none"
        return (
            "{{ (100 / ("
            + percentage_step
            + ")) | round(0) | int if ("
            + percentage_step
            + ") > 0 else "
            + fallback_expression
            + " }}"
        )
    attribute_name = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(
        property_name,
        property_name,
    )
    expression = f"state_attr({entity_id!r}, {attribute_name!r})"
    fallback = _native_source_helper_default(
        platform or source_platform,
        property_name,
    )
    if fallback is None or not use_fallback:
        return f"{{{{ {expression} }}}}"
    return (
        "{{ "
        + expression
        + " if "
        + expression
        + " is not none else "
        + repr(_plain_options(fallback))
        + " }}"
    )


def _native_reference_templates(
    platform: str,
    entity_ids: list[str],
    states: list,
    *, _legacy_helpers: bool = False,
) -> dict[str, str]:
    """Generate editable native Jinja helpers for source entities."""
    if not entity_ids or len(entity_ids) != len(states):
        return {}
    templates = {}
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()):
        if platform == "media_player" and property_name not in {
            "supported_features", "source_list", "sound_mode_list", "group_members",
        }:
            # Session data may first appear long after creation. Always read
            # live sources, preferring a playing/paused/buffering player. Do
            # not average positions/volumes or freeze missing fields to literals.
            templates[property_name] = _media_player_priority_template(
                property_name, entity_ids,
            )
            continue
        if property_name == "native_unit_of_measurement":
            fallback = next((unit for state in states if (unit := _source_metadata_unit(state))), None)
            templates[property_name] = _source_metadata_template(
                entity_ids, "unit_of_measurement", fallback,
            )
            continue
        if property_name == "air_quality" and len(entity_ids) > 1:
            source_values = [
                _air_quality_source_expression(entity_id)
                for entity_id in entity_ids
            ]
            templates[property_name] = (
                "{% set ns = namespace(value='unknown') %}"
                "{% for source in ["
                + ", ".join(source_values)
                + "] %}{% set value = source | string | trim | lower "
                "| replace('-', '_') | replace(' ', '_') %}"
                "{% if ns.value == 'unknown' and value in ['good', 'fair', "
                "'moderate', 'poor', 'very_poor', 'extremely_poor'] %}"
                "{% set ns.value = value %}{% endif %}{% endfor %}{{ ns.value }}"
            )
            continue
        if platform == "light" and property_name == "is_on" and len(entity_ids) > 1:
            # A combined light remains controllable while one physical bulb is
            # offline.  Its state is on when any responding source is on;
            # unknown/unavailable sources are excluded rather than treated as
            # an explicit off response.
            templates[property_name] = (
                "{% set values = ["
                + ", ".join(f"states({entity_id!r})" for entity_id in entity_ids)
                + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list %}"
                "{{ (values | select('eq', 'on') | list | count) > 0 }}"
            )
            continue
        source_templates = [
            _native_source_template(
                entity_id,
                state,
                property_name,
                platform,
                use_fallback=len(entity_ids) == 1,
            )
            for entity_id, state in zip(entity_ids, states, strict=True)
        ]
        aliases = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES
        source_has_values = [
            (platform == "air_quality" and property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES)
            or property_name in state.attributes
            or aliases.get(property_name) in state.attributes
            or property_name
            in {
                "is_on",
                "reports_position",
                "source_entity",
                *NATIVE_TEMPLATE_STATE_PROPERTIES,
                *NATIVE_TEMPLATE_BOOLEAN_STATE_VALUES,
            }
            or (platform, property_name) in NATIVE_TEMPLATE_SUPPORTED_FEATURE_MASKS
            or (platform == "calendar" and property_name == "event")
            or (platform == "event" and property_name == "event_attributes")
            or (
                platform == "fan"
                and property_name == "speed_count"
                and "percentage_step" in state.attributes
            )
            for state in states
        ]
        attribute_name = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(
            property_name,
            property_name,
        )
        source_templates = [
            template or f"{{{{ state_attr({entity_id!r}, {attribute_name!r}) }}}}"
            for entity_id, template in zip(entity_ids, source_templates, strict=True)
        ]
        if len(source_templates) == 1:
            templates[property_name] = source_templates[0] or _literal_template(
                _native_source_helper_default(platform, property_name)
            )
            continue

        values = []
        for state in states:
            attribute_name = property_name
            if attribute_name not in state.attributes:
                attribute_name = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(
                    property_name,
                    "",
                )
            values.append(
                state.attributes.get(attribute_name) if attribute_name else state.state
            )
        merged_template = _merged_native_template(
            platform,
            property_name,
            source_templates,
            values,
            entity_ids=None if _legacy_helpers else entity_ids,
            empty_value=(
                repr(_plain_options(_native_source_helper_default(platform, property_name)))
                if not _legacy_helpers and not any(source_has_values)
                else None
            ),
        )
        if platform == "climate" and property_name in {"min_temp", "max_temp", "target_temperature_step"}:
            mins = [f"state_attr({s!r}, 'min_temp')" for s in entity_ids]
            maxs = [f"state_attr({s!r}, 'max_temp')" for s in entity_ids]
            aggregate = "max" if property_name != "max_temp" else "min"
            expression_values = ", ".join(
                t.removeprefix("{{").removesuffix("}}").strip() for t in source_templates)
            if all("{%" not in t for t in source_templates):
                merged_template = (
                    "{% set lows = [" + ", ".join(mins) + "] | select('is_number') | list %}"
                    "{% set highs = [" + ", ".join(maxs) + "] | select('is_number') | list %}"
                    "{% if lows and highs and lows|max <= highs|min %}"
                    "{{ [" + expression_values + "] | select('is_number') | " + aggregate + " }}"
                    "{% else %}" + merged_template + "{% endif %}"
                )
        fallback = _native_source_helper_default(platform, property_name)
        if not _legacy_helpers or (
            (platform, property_name) in NATIVE_TEMPLATE_MODE_PROPERTIES
            or property_name in NATIVE_TEMPLATE_MODE_LIST_PROPERTIES
            or any(source_has_values)
            or (
                platform in {"climate", "humidifier"}
                and property_name in {"current_humidity", "hvac_action", "action"}
            )
        ):
            templates[property_name] = merged_template
        else:
            templates[property_name] = _literal_template(fallback)
    return templates


def _merged_native_template(
    platform: str,
    property_name: str,
    source_templates: list[str],
    values: list[Any],
    *, entity_ids: list[str] | None = None, empty_value: str | None = None,
) -> str:
    """Combine native source expressions according to their value shape."""
    if platform == "climate" and property_name == "hvac_action":
        return (
            "{% set values = [" + ", ".join(
                t.removeprefix("{{").removesuffix("}}").strip() for t in source_templates
            ) + "] %}{% set ns = namespace(value='off', found=false) %}"
            "{% for action in ['heating','cooling','drying','fan','preheating','defrosting','idle','off'] %}"
            "{% if not ns.found and action in values %}{% set ns.value = action %}"
            "{% set ns.found = true %}{% endif %}{% endfor %}{{ ns.value }}"
        )
    if entity_ids is not None:
        prefix = ""
        readers = []
        for index, (entity_id, template) in enumerate(zip(entity_ids, source_templates, strict=True)):
            if "{%" in template:
                # Macro scope isolates statement helpers' local namespaces;
                # as_function preserves native types instead of rendering text.
                statements, _, result = template.rpartition("{{")
                expression = result.removesuffix("}}").strip()
                name = f"read_native_{index}"
                prefix += (
                    "{% macro " + name + "(returns) %}" + statements
                    + "{% do returns(" + expression + ") %}{% endmacro %}"
                    + "{% set " + name + " = " + name + " | as_function %}"
                )
                expression = name + "()"
            else:
                expression = template.removeprefix("{{").removesuffix("}}").strip()
            readers.append(
                "{{ ((" + expression + ") if states(" + repr(entity_id)
                + ") not in ['unknown', 'unavailable'] else none) }}"
            )
        return prefix + _merged_native_template(
            platform, property_name, readers, values, empty_value=empty_value,
        )
    expressions = [
        template.removeprefix("{{").removesuffix("}}").strip()
        for template in source_templates
    ]
    if (platform, property_name) in NATIVE_TEMPLATE_MODE_PROPERTIES:
        return (
            "{% set values = [" + ", ".join(expressions)
            + "] | select('string') | reject('in', ['unknown', 'unavailable', '']) | list %}"
            "{{ values[0] if values else none }}"
        )
    if property_name in NATIVE_TEMPLATE_BOOLEAN_ANY_PROPERTIES:
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('boolean') | list %}"
            "{{ (values | select | list | count) > 0 }}"
        )
    if property_name in NATIVE_TEMPLATE_BOOLEAN_PROPERTIES or all(
        isinstance(value, bool) for value in values
    ):
        result = "(values | count) > 0 and (values | reject | list | count) == 0"
        if empty_value is not None:
            result = "(" + result + ") if values else " + empty_value
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('boolean') | list %}"
            "{{ " + result + " }}"
        )
    if property_name in NATIVE_TEMPLATE_BITMASK_PROPERTIES:
        bitmask = f"({expressions[0]} | int(0))"
        for expression in expressions[1:]:
            bitmask = f"({bitmask} | bitwise_or({expression} | int(0)))"
        if platform == "media_player" and property_name == "supported_features":
            allowed = int(MATTERBRIDGE_MEDIA_PLAYER_FEATURE_MASK
                          | MediaPlayerEntityFeature.SELECT_SOURCE
                          | MediaPlayerEntityFeature.SELECT_SOUND_MODE)
            bitmask = (
                f"({bitmask} | bitwise_and("
                f"{allowed}))"
            )
        return f"{{{{ {bitmask} }}}}"
    if property_name in NATIVE_TEMPLATE_MINIMUM_PROPERTIES:
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('is_number') | map('float') | list %}"
            "{{ (values | min) if values else " + (empty_value or "none") + " }}"
        )
    if property_name in NATIVE_TEMPLATE_MAXIMUM_PROPERTIES:
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('is_number') | map('float') | list %}"
            "{{ (values | max) if values else " + (empty_value or "none") + " }}"
        )
    if platform == "datetime" and property_name == "native_value":
        return _latest_datetime_helper_template(expressions, "none")
    if property_name in NATIVE_TEMPLATE_DATETIME_PROPERTIES:
        return _latest_datetime_helper_template(expressions, "none")
    if platform in {"date", "time"} and property_name == "native_value":
        return (
            "{{ ["
            + ", ".join(expressions)
            + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) "
            "| list | sort | last | default(none) }}"
        )
    if platform == "text" and property_name == "native_value":
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list %}"
            "{{ values | join('') }}"
        )
    if (
        property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES
        or (platform == "number" and property_name == "native_value")
        or all(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            for value in values
        )
    ):
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('is_number') | map('float') | list %}"
            "{{ (values | average) if values else " + (empty_value or "none") + " }}"
        )
    if property_name in NATIVE_TEMPLATE_ATOMIC_LIST_PROPERTIES:
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('list') | list %}"
            "{{ values[0] if values else " + (empty_value or "none") + " }}"
        )
    if property_name in NATIVE_TEMPLATE_LIST_PROPERTIES or all(
        isinstance(value, (list, tuple, set)) for value in values
    ):
        fallback_values = []
        for items in values:
            if isinstance(items, (list, tuple, set)):
                fallback_values.extend(
                    item for item in items if item not in fallback_values
                )
        if not fallback_values:
            fallback = _native_source_helper_default(platform, property_name)
            if isinstance(fallback, list):
                fallback_values = fallback
        result = "ns.values"
        if property_name == "hvac_modes" and fallback_values:
            result += " if ns.values else " + repr(_plain_options(fallback_values))
        # Fan preset names are source command values.  Do not translate or
        # case-fold them, but discard whitespace-only and presentation-only
        # duplicates while combining multiple physical fans.
        item_expression = "value | trim" if (
            platform == "fan" and property_name == "preset_modes"
        ) else "value"
        item_condition = (
            "value is string and (value | trim) and (value | trim) not in ns.values"
            if platform == "fan" and property_name == "preset_modes"
            else "value not in ns.values"
        )
        return (
            "{% set ns = namespace(values=[]) %}"
            "{% for items in ["
            + ", ".join(expressions)
            + "] %}{% if items is list %}{% for value in items %}"
            + "{% if " + item_condition + " %}{% set ns.values = ns.values + ["
            + item_expression + "] %}"
            "{% endif %}{% endfor %}{% endif %}{% endfor %}{{ " + result + " }}"
        )
    if property_name in NATIVE_TEMPLATE_MAPPING_PROPERTIES or all(
        isinstance(value, Mapping) for value in values
    ):
        return (
            "{% set ns = namespace(value={}) %}{% for item in ["
            + ", ".join(expressions)
            + "] %}{% if item is mapping %}"
            "{% set ns.value = dict((ns.value.items() | list) + (item.items() | list)) %}"
            "{% endif %}{% endfor %}{{ ns.value }}"
        )
    return (
        "{% set values = ["
        + ", ".join(expressions)
        + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list %}"
        "{{ values[0] if values else " + (empty_value or "none") + " }}"
    )


def _native_source_attribute_names(platform: str, state) -> set[str]:
    """Return source attributes already represented by native templates."""
    attributes = state.attributes
    names = set()
    if platform == "fan":
        # percentage_step is converted into the native speed_count helper. It
        # must not also become a generic attribute template.
        names.update(FAN_NATIVE_ATTRIBUTE_FIELDS & attributes.keys())
    elif platform == "calendar":
        names.update(CALENDAR_EVENT_SOURCE_ATTRIBUTES & attributes.keys())
    elif platform == "event":
        # event_attributes copies the complete source mapping and the event
        # platform publishes it again as native state attributes.
        names.update(attributes.keys())
    for property_name in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()):
        if property_name in attributes:
            names.add(property_name)
        alias = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(property_name)
        if alias in attributes:
            names.add(alias)
    return names


def _merged_attribute_template(
    entity_ids: list[str],
    attribute_name: str,
    values: list[Any],
    *, _legacy_helpers: bool = False,
) -> str:
    """Build a type-aware Jinja helper for one common source attribute."""
    expressions = [
        f"state_attr({entity_id!r}, {attribute_name!r})" for entity_id in entity_ids
    ]
    if all(isinstance(value, bool) for value in values):
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('boolean') | list %}"
            "{{ (values | count) > 0 and (values | reject | list | count) == 0 }}"
        )
    if all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in values
    ):
        return (
            "{% set values = ["
            + ", ".join(expressions)
            + "] | select('is_number') | map('float') | list %}"
            "{{ (values | average) if values else none }}"
        )
    if all(isinstance(value, Mapping) for value in values):
        if not _legacy_helpers:
            return (
                "{% set ns = namespace(value={}) %}{% for item in ["
                + ", ".join(expressions)
                + "] %}{% if item is mapping %}"
                "{% set ns.value = dict((ns.value.items() | list) + (item.items() | list)) %}"
                "{% endif %}{% endfor %}{{ ns.value }}"
            )
        merged = f"({expressions[0]} | default({{}}, true))"
        for expression in expressions[1:]:
            merged = (
                "dict(("
                + merged
                + ".items() | list) + (("
                + expression
                + " | default({}, true)).items() | list))"
            )
        return f"{{{{ {merged} }}}}"
    if all(isinstance(value, (list, tuple, set)) for value in values):
        lists = [f"({item} | default([], true) | list)" for item in expressions]
        return (
            "{% set ns = namespace(values=[]) %}{% for value in "
            + " + ".join(lists)
            + " %}{% if value not in ns.values %}"
            "{% set ns.values = ns.values + [value] %}"
            "{% endif %}{% endfor %}{{ ns.values }}"
        )
    if all(isinstance(value, str) for value in values):
        return (
            "{{ "
            + " ~ ".join(f"({item} | default('', true))" for item in expressions)
            + " }}"
        )
    return (
        "{% set values = ["
        + ", ".join(expressions)
        + "] | reject('eq', none) | list %}"
        "{{ values[0] if values else none }}"
    )


def _attribute_reference_templates(
    platform: str,
    entity_ids: list[str],
    states: list,
    *, _legacy_helpers: bool = False,
) -> dict[str, str]:
    """Generate dynamic helpers for source attributes not handled natively."""
    if not states:
        return {}

    attribute_names = {
        name
        for state in states
        for name in state.attributes
        if isinstance(name, str) and name.strip()
    }
    attribute_names.difference_update(_ATTRIBUTE_HELPER_METADATA_NAMES)
    attribute_names.difference_update(RESERVED_VIRTUAL_ATTRIBUTE_NAMES)
    for state in states:
        attribute_names.difference_update(
            _native_source_attribute_names(platform, state),
        )

    templates = {}
    for attribute_name in sorted(attribute_names):
        available = [
            (entity_id, state.attributes[attribute_name])
            for entity_id, state in zip(entity_ids, states, strict=True)
            if attribute_name in state.attributes
        ]
        values = [value for _entity_id, value in available]
        if len(entity_ids) == 1:
            templates[attribute_name] = (
                f"{{{{ state_attr({entity_ids[0]!r}, {attribute_name!r}) }}}}"
            )
        else:
            templates[attribute_name] = _merged_attribute_template(
                entity_ids,
                attribute_name,
                values,
                _legacy_helpers=_legacy_helpers,
            )
    return templates


def _shorten_generated_text(value: str, max_length: int) -> str:
    """Shorten generated UI defaults without touching user-submitted values."""
    value = " ".join(str(value).split())
    if len(value) <= max_length:
        return value
    return value[: max_length - 3].rstrip() + "..."


def _heating_only_climate(state) -> bool:
    """Return whether a climate source represents a heat-only appliance."""
    raw_modes = state.attributes.get("hvac_modes")
    if not isinstance(raw_modes, (list, tuple, set, frozenset)):
        return False
    modes = {str(mode).strip().lower() for mode in raw_modes if str(mode).strip()}
    return {"off", "heat"}.issubset(modes) and not modes.intersection(
        {"cool", "dry", "heat_cool"}
    )


def _boiler_source_profile(
    entity_ids: list[str],
    states: list,
) -> tuple[int, str | None] | None:
    """Return the climate index and optional hot-water switch for a boiler."""
    climate_indexes = [
        index
        for index, entity_id in enumerate(entity_ids)
        if entity_id.startswith("climate.")
    ]
    switch_ids = [
        entity_id for entity_id in entity_ids if entity_id.startswith("switch.")
    ]
    if len(entity_ids) == 2 and len(climate_indexes) == 1 and len(switch_ids) == 1:
        return climate_indexes[0], switch_ids[0]
    if (
        len(entity_ids) == 1
        and len(climate_indexes) == 1
        and _heating_only_climate(states[climate_indexes[0]])
    ):
        return climate_indexes[0], None
    return None


def _boiler_air_conditioner_profile(
    entity_ids: list[str],
    states: list,
) -> tuple[int, int, str | None] | None:
    """Identify a boiler plus cooling climate pair.

    A boiler commonly reports ``fan_only`` while making hot water.  That is
    not a room-conditioning mode, so it must not mask an active air
    conditioner when the two appliances are exposed as one climate entity.
    """
    if len(entity_ids) not in {2, 3}:
        return None
    climate_indexes = [
        index
        for index, entity_id in enumerate(entity_ids)
        if entity_id.startswith("climate.")
    ]
    hot_water_switches = [
        entity_id for entity_id in entity_ids if entity_id.startswith("switch.")
    ]
    if len(climate_indexes) != 2 or len(hot_water_switches) != len(entity_ids) - 2:
        return None
    boiler_indexes = [
        index for index in climate_indexes if _heating_only_climate(states[index])
    ]
    if len(boiler_indexes) != 1:
        return None
    boiler_index = boiler_indexes[0]
    air_conditioner_index = next(
        index for index in climate_indexes if index != boiler_index
    )
    air_conditioner_modes = {
        str(mode).strip().lower()
        for mode in states[air_conditioner_index].attributes.get("hvac_modes", ())
    }
    if not air_conditioner_modes.intersection({"cool", "dry", "heat_cool"}):
        return None
    return boiler_index, air_conditioner_index, next(iter(hot_water_switches), None)


def _boiler_air_conditioner_mode_template(
    boiler_entity_id: str,
    air_conditioner_entity_id: str,
) -> str:
    """Represent an active boiler and AC as the composite simultaneous mode."""
    return (
        "{% set air_conditioner = states("
        + repr(air_conditioner_entity_id)
        + ") %}{% set boiler = states("
        + repr(boiler_entity_id)
        + ") %}{% set air_conditioner_active = air_conditioner not in "
        "['off', 'unknown', 'unavailable', 'none', ''] %}{{ 'heat_cool' "
        "if boiler == 'heat' and air_conditioner_active else "
        "(air_conditioner if air_conditioner_active else "
        "('heat' if boiler == 'heat' else 'off')) }}"
    )


def _boiler_air_conditioner_hvac_modes_template(
    boiler_entity_id: str,
    air_conditioner_entity_id: str,
    air_conditioner_state,
) -> str:
    """Expose modes implemented by sources that are currently reachable."""
    fallback_modes = [
        str(mode).strip().lower()
        for mode in air_conditioner_state.attributes.get("hvac_modes", ())
        if str(mode).strip()
    ]
    return (
        "{% set air_conditioner_available = states("
        + repr(air_conditioner_entity_id)
        + ") not in ['unknown', 'unavailable', 'none', ''] %}"
        "{% set boiler_available = states("
        + repr(boiler_entity_id)
        + ") not in ['unknown', 'unavailable', 'none', ''] %}"
        "{% set modes = state_attr("
        + repr(air_conditioner_entity_id)
        + ", 'hvac_modes') | default("
        + repr(fallback_modes)
        + ", true) %}{% set all_air_conditioner_modes = "
        "(modes | select('in', ['cool', 'heat_cool', 'auto', 'dry', 'fan_only']) | list "
        "if air_conditioner_available and modes is list else []) %}{% set "
        "air_conditioner_modes = all_air_conditioner_modes | reject('eq', 'heat_cool') "
        "| list %}{{ ['off'] + air_conditioner_modes + (['heat_cool'] if "
        "boiler_available and all_air_conditioner_modes else []) + "
        "(['heat'] if boiler_available else []) }}"
    )


def _boiler_air_conditioner_native_template(
    property_name: str,
    boiler_entity_id: str,
    boiler_state,
    air_conditioner_entity_id: str,
    air_conditioner_state,
) -> str:
    """Read native values from the appliance currently conditioning the room."""
    boiler_template = _native_source_template(
        boiler_entity_id, boiler_state, property_name, "climate"
    )
    air_conditioner_template = _native_source_template(
        air_conditioner_entity_id,
        air_conditioner_state,
        property_name,
        "climate",
    )
    return (
        "{% if states("
        + repr(air_conditioner_entity_id)
        + ") not in ['off', 'unknown', 'unavailable', 'none', ''] %}"
        + air_conditioner_template
        + "{% else %}"
        + boiler_template
        + "{% endif %}"
    )


def _climate_source_command_action(
    command: str,
    entity_id: str,
    state,
) -> dict[str, Any] | None:
    """Build one climate command action when its source supports it."""
    key = ("climate", command)
    required_features = _SOURCE_COMMAND_FEATURES.get(key)
    capability_attributes = _SOURCE_COMMAND_CAPABILITY_ATTRIBUTES.get(key, ())
    if required_features is not None and not _source_supports_command(
        state, required_features, capability_attributes
    ):
        return None
    service = VIRTUAL_ENTITY_PROXY_SERVICE_OVERRIDES.get(key, command)
    data = _source_command_data_template("climate", command, entity_id)
    if data is None:
        data = (
            {"hvac_mode": "{{ hvac_mode }}"}
            if command == "set_hvac_mode"
            else "{{ command_data }}"
        )
    return {
        "action": f"climate.{service}",
        "target": {ATTR_ENTITY_ID: entity_id},
        "data": data,
    }


def _boiler_air_conditioner_active_condition(
    air_conditioner_entity_id: str,
) -> str:
    """Return an action condition selecting an active air conditioner."""
    return (
        "{{ states(" + repr(air_conditioner_entity_id) + ") not in "
        "['off', 'unknown', 'unavailable', 'none', ''] }}"
    )


def _boiler_air_conditioner_command_actions(
    boiler_entity_id: str,
    air_conditioner_entity_id: str,
    hot_water_switch_id: str | None,
    boiler_state,
    air_conditioner_state,
    boiler_temperature_calibration_template: str | None = None,
) -> dict[str, Any]:
    """Route HVAC modes only to the appliance that implements them."""
    air_conditioner_modes = [
        str(mode).strip().lower()
        for mode in air_conditioner_state.attributes.get("hvac_modes", ())
        if str(mode).strip().lower() not in {"", "off", "heat"}
    ]
    boiler_modes = {
        str(mode).strip().lower()
        for mode in boiler_state.attributes.get("hvac_modes", ())
        if str(mode).strip()
    }
    # ``fan_only`` is the preferred raw-boiler standby mode: for SiHAS this
    # keeps hot-water mode active without room heating.  Use auto only when a
    # source does not expose fan_only, and never send either raw-only mode to
    # a virtual off/heat boiler alias.
    off_hvac_mode = next(
        (mode for mode in ("fan_only", "auto", "off") if mode in boiler_modes),
        "off",
    )
    boiler_off = _boiler_mode_action_sequence(
        boiler_entity_id,
        hot_water_switch_id,
        "off",
        off_hvac_mode=off_hvac_mode,
    )
    boiler_heat = _boiler_mode_action_sequence(
        boiler_entity_id, hot_water_switch_id, "heat"
    )
    air_conditioner_off = {
        "action": "climate.set_hvac_mode",
        "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
        "data": {"hvac_mode": "off"},
    }
    default_air_conditioner_mode = air_conditioner_modes[0]
    # ``heat_cool`` is the composite's explicit simultaneous-operation mode.
    # A Nest can implement it natively, while a cooling-only AC implements the
    # AC half with its most capable available room-conditioning mode.
    simultaneous_air_conditioner_mode = next(
        (
            mode
            for mode in ("heat_cool", "auto", "cool", "dry", "fan_only")
            if mode in air_conditioner_modes
        ),
        None,
    )
    turn_on_air_conditioner = {
        "action": "climate.set_hvac_mode",
        "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
        "data": {"hvac_mode": default_air_conditioner_mode},
    }
    # async_turn_on selects the first advertised non-off mode.  If that mode
    # is heat_cool, it has the same explicit simultaneous-operation contract
    # as async_set_hvac_mode(heat_cool); do not silently put the boiler into
    # standby merely because an integration exposes no cooling-only mode.
    turn_on = (
        [*boiler_heat, turn_on_air_conditioner]
        if default_air_conditioner_mode == "heat_cool"
        else [*boiler_off, turn_on_air_conditioner]
    )
    mode_choices = [
        {
            "conditions": "{{ hvac_mode == 'heat' }}",
            "sequence": [
                air_conditioner_off,
                *boiler_heat,
            ],
        }
    ]
    if simultaneous_air_conditioner_mode is not None:
        # Treat heat_cool as an explicit simultaneous-operation request for
        # this composite: keep the boiler heating while the compatible AC/Nest
        # enters its own automatic heating/cooling mode.
        mode_choices.append(
            {
                "conditions": "{{ hvac_mode == 'heat_cool' }}",
                "sequence": [
                    *boiler_heat,
                    {
                        "action": "climate.set_hvac_mode",
                        "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
                        "data": {"hvac_mode": simultaneous_air_conditioner_mode},
                    },
                ],
            }
        )
    mode_choices.append(
        {
            "conditions": "{{ hvac_mode in " + repr(air_conditioner_modes) + " }}",
            "sequence": [
                *boiler_off,
                {
                    "action": "climate.set_hvac_mode",
                    "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
                    "data": {"hvac_mode": "{{ hvac_mode }}"},
                },
            ],
        }
    )
    actions = {
        "set_hvac_mode": [
            {
                "choose": mode_choices,
                "default": [*boiler_off, air_conditioner_off],
            }
        ],
        # VirtualClimate.async_turn_on selects the first non-off advertised
        # mode. If the AC is unavailable, the dynamic mode template exposes
        # only heat; use the reachable boiler instead of a stale AC default.
        "turn_on": [
            {
                "choose": [
                    {
                        "conditions": (
                            "{{ states(" + repr(air_conditioner_entity_id) + ") not in "
                            "['unknown', 'unavailable', 'none', ''] }}"
                        ),
                        "sequence": turn_on,
                    }
                ],
                "default": boiler_heat,
            }
        ],
        "turn_off": [*boiler_off, air_conditioner_off],
    }
    active_air_conditioner = _boiler_air_conditioner_active_condition(
        air_conditioner_entity_id
    )
    ac_only_commands = {
        "set_fan_mode",
        "set_preset_mode",
        "set_swing_mode",
        "set_swing_horizontal_mode",
    }
    ac_only_command_values = {
        "set_fan_mode": ("fan_mode", "fan_modes"),
        "set_preset_mode": ("preset_mode", "preset_modes"),
        "set_swing_mode": ("swing_mode", "swing_modes"),
        "set_swing_horizontal_mode": (
            "swing_horizontal_mode",
            "swing_horizontal_modes",
        ),
    }
    for command in VIRTUAL_ENTITY_COMMANDS.get("climate", ()):
        if (
            command in actions
            or ("climate", command) in VIRTUAL_ENTITY_NON_SERVICE_COMMANDS
        ):
            continue
        boiler_action = _climate_source_command_action(
            command, boiler_entity_id, boiler_state
        )
        air_conditioner_action = _climate_source_command_action(
            command, air_conditioner_entity_id, air_conditioner_state
        )
        if command in ac_only_commands:
            # Fan, preset, and swing settings belong to the air conditioner;
            # broadcasting them to a boiler can fail or change an unrelated
            # appliance setting. They must not require the boiler to expose
            # the same capability, and direct service calls while the AC is
            # inactive or with a stale choice must not wake or reconfigure it.
            if air_conditioner_action is not None:
                value_name, values_attribute = ac_only_command_values[command]
                actions[command] = [
                    {
                        "choose": [
                            {
                                "conditions": (
                                    "{{ states("
                                    + repr(air_conditioner_entity_id)
                                    + ") not in "
                                    "['off', 'unknown', 'unavailable', 'none', ''] and "
                                    + value_name
                                    + " in (state_attr("
                                    + repr(air_conditioner_entity_id)
                                    + ", "
                                    + repr(values_attribute)
                                    + ") or []) }}"
                                ),
                                "sequence": [air_conditioner_action],
                            }
                        ],
                    }
                ]
            continue
        if boiler_action is None or air_conditioner_action is None:
            continue
        boiler_write_sequence = []
        if hot_water_switch_id:
            boiler_write_sequence.append({
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: hot_water_switch_id},
            })
        boiler_write_sequence.append(boiler_action)
        if command == "set_temperature":
            # Explicit HVAC mode plus temperature must perform a complete
            # ownership hand-off.  Automations, dashboards, and Assist often
            # send these together; routing only the setpoint can otherwise
            # leave the previously active appliance conditioning the room.
            # Keep Nest-style ranges intact by bypassing the single-value
            # rounding helper only for their final set-temperature action.
            choose = [
                {
                    "conditions": "{{ hvac_mode is defined and hvac_mode == 'off' }}",
                    "sequence": [*boiler_off, air_conditioner_off],
                }
            ]
            range_action = dict(air_conditioner_action)
            range_action["data"] = "{{ command_data }}"
            air_conditioner_mode_action = {
                "action": "climate.set_hvac_mode",
                "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
                "data": {"hvac_mode": "{{ hvac_mode }}"},
            }
            if simultaneous_air_conditioner_mode is not None:
                choose.append(
                    {
                        "conditions": (
                            "{{ hvac_mode is defined and hvac_mode == 'heat_cool' }}"
                        ),
                        "sequence": [
                            *boiler_heat,
                            {
                                "action": "climate.set_hvac_mode",
                                "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
                                "data": {
                                    "hvac_mode": simultaneous_air_conditioner_mode
                                },
                            },
                            range_action,
                        ],
                    }
                )
            if "auto" in air_conditioner_modes:
                choose.append(
                    {
                        "conditions": (
                            "{{ hvac_mode is defined and hvac_mode == 'auto' }}"
                        ),
                        "sequence": [
                            *boiler_off,
                            {
                                "action": "climate.set_hvac_mode",
                                "target": {ATTR_ENTITY_ID: air_conditioner_entity_id},
                                "data": {"hvac_mode": "auto"},
                            },
                            range_action,
                        ],
                    }
                )
            choose.extend(
                [
                    {
                        "conditions": (
                            "{{ hvac_mode is defined and hvac_mode in "
                            + repr(air_conditioner_modes)
                            + " }}"
                        ),
                        "sequence": [
                            *boiler_off,
                            air_conditioner_mode_action,
                            air_conditioner_action,
                        ],
                    },
                    {
                        "conditions": (
                            "{{ hvac_mode is defined and hvac_mode == 'heat' }}"
                        ),
                        # A combined mode-and-temperature request is how some
                        # dashboards (and voice assistants) switch from AC auto
                        # to heating.  Do the same hand-off as set_hvac_mode:
                        # otherwise the AC can remain actively auto-conditioning
                        # while the boiler receives only a setpoint write.
                        "sequence": [
                            air_conditioner_off,
                            *boiler_heat,
                            boiler_action,
                        ],
                    },
                    {
                        # A mode command may have completed locally before its
                        # physical boiler source publishes the new state.  An
                        # air conditioner which is *already* heating is different:
                        # it owns the currently displayed room setpoint, even
                        # though both appliances share the virtual ``heat`` mode.
                        # Route only the stale-source case to the boiler.
                        "conditions": (
                            "{{ this is not none and this.state == 'heat' and states("
                            + repr(air_conditioner_entity_id)
                            + ") != 'heat' }}"
                        ),
                        "sequence": boiler_write_sequence,
                    },
                    {
                        "conditions": (
                            "{{ this is not none and this.state in "
                            + repr(air_conditioner_modes)
                            + " }}"
                        ),
                        "sequence": [air_conditioner_action],
                    },
                    {
                        "conditions": active_air_conditioner,
                        "sequence": [air_conditioner_action],
                    },
                ]
            )
            actions[command] = {
                # The boiler's water/setpoint range (for example 0–80 °C) is
                # intentionally wider than an active air conditioner's room
                # range.  Do not run VirtualClimate's optimistic room-range
                # validation after the source action: the source owns the
                # authoritative clamp and will publish the resulting value.
                "optimistic": False,
                "sequence": [
                    {
                        "choose": choose,
                        "default": boiler_write_sequence,
                    }
                ],
            }
        else:
            # Temperature/humidity writes follow the appliance currently
            # providing room conditioning, preserving the inactive one's set
            # point for its next use.
            actions[command] = [
                {
                    "choose": [
                        {
                            "conditions": active_air_conditioner,
                            "sequence": [air_conditioner_action],
                        }
                    ],
                    "default": boiler_write_sequence,
                }
            ]
    if boiler_temperature_calibration_template:
        _apply_boiler_temperature_calibration(
            actions,
            boiler_entity_id,
            boiler_temperature_calibration_template,
        )
    return actions


def _apply_boiler_temperature_calibration(
    actions: dict[str, Any],
    boiler_entity_id: str,
    calibration_template: str,
) -> None:
    """Map virtual room requests to boiler water setpoints before clamping."""
    visited_actions: set[int] = set()

    def apply_to_sequence(sequence: list[dict[str, Any]]) -> None:
        index = 0
        while index < len(sequence):
            action = sequence[index]
            if not isinstance(action, dict):
                index += 1
                continue
            # Generated branches can share the same service action object.
            # Apply the formula once, even when several routes reach it.
            if id(action) in visited_actions:
                index += 1
                continue
            visited_actions.add(id(action))
            if (
                action.get("action") == "climate.set_temperature"
                and action.get("target", {}).get(ATTR_ENTITY_ID) == boiler_entity_id
                and isinstance(action.get("data"), str)
            ):
                # Render the calibrated mapping on the service action itself.
                # A preceding ``variables`` action is scoped to that action
                # rather than its following sibling in Home Assistant scripts,
                # so it leaves this service with the original command_data.
                calibrated_command_data = (
                    "{% if command_data.get('temperature') is number %}"
                    "{% set boiler_calibrated_temperature %}"
                    + calibration_template
                    + "{% endset %}{% set command_data = dict(command_data, temperature="
                    "(boiler_calibrated_temperature | float(command_data.get('temperature')))) %}"
                    "{% endif %}"
                    + action["data"]
                )
                action["data"] = calibrated_command_data
                index += 1
                continue
            for choice in action.get("choose", []):
                if isinstance(choice, Mapping) and isinstance(
                    choice.get("sequence"), list
                ):
                    apply_to_sequence(choice["sequence"])
            if isinstance(action.get("default"), list):
                apply_to_sequence(action["default"])
            index += 1

    specification = actions.get("set_temperature")
    if isinstance(specification, dict):
        sequence = specification.get("sequence")
    else:
        sequence = specification
    if isinstance(sequence, list):
        apply_to_sequence(sequence)


def _humidifier_component_profile(
    entity_ids: Collection[str],
) -> dict[str, int] | None:
    """Return source roles for a humidifier split across helper entities."""
    roles: dict[str, int] = {}
    allowed_domains = {"number", "select", "sensor", "switch"}
    for index, entity_id in enumerate(entity_ids):
        domain = entity_id.split(".", 1)[0]
        if domain not in allowed_domains or domain in roles:
            return None
        roles[domain] = index
    if not {"number", "sensor", "switch"} <= roles.keys():
        return None
    return roles


def _humidifier_component_native_templates(
    entity_ids: list[str],
    states: list,
    profile: Mapping[str, int],
) -> dict[str, str]:
    """Build native humidifier properties from separate control entities."""
    number_id = entity_ids[profile["number"]]
    sensor_id = entity_ids[profile["sensor"]]
    switch_id = entity_ids[profile["switch"]]
    select_id = entity_ids[profile["select"]] if "select" in profile else None
    number_state = states[profile["number"]]
    templates = {
        "is_on": (
            f"{{{{ states({switch_id!r}) not in ['off', 'unknown', 'unavailable'] }}}}"
        ),
        "device_class": "{{ 'dehumidifier' }}",
        "action": (f"{{{{ 'drying' if states({switch_id!r}) == 'on' else 'off' }}}}"),
        "available_modes": (
            f"{{{{ state_attr({select_id!r}, 'options') | default([], true) | list }}}}"
            if select_id
            else "{{ [] }}"
        ),
        "mode": (
            f"{{{{ states({select_id!r}) if states({select_id!r}) not in "
            "['unknown', 'unavailable'] else none }}"
            if select_id
            else "{{ none }}"
        ),
        "current_humidity": (f"{{{{ states({sensor_id!r}) | float(none) }}}}"),
        "target_humidity": (f"{{{{ states({number_id!r}) | float(none) }}}}"),
        "min_humidity": _native_source_template(
            number_id, number_state, "native_min_value", "number"
        ),
        "max_humidity": _native_source_template(
            number_id, number_state, "native_max_value", "number"
        ),
        "target_humidity_step": _native_source_template(
            number_id, number_state, "native_step", "number"
        ),
    }
    return templates


def _humidifier_component_command_actions(
    entity_ids: list[str],
    profile: Mapping[str, int],
) -> dict[str, Any]:
    """Build humidifier commands for separate number/select/switch helpers."""
    number_id = entity_ids[profile["number"]]
    switch_id = entity_ids[profile["switch"]]
    actions: dict[str, Any] = {
        "turn_off": [
            {
                "action": "switch.turn_off",
                "target": {ATTR_ENTITY_ID: switch_id},
            }
        ],
        "turn_on": [
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: switch_id},
            }
        ],
        "set_humidity": [
            {
                "action": "number.set_value",
                "target": {ATTR_ENTITY_ID: number_id},
                "data": {"value": "{{ humidity }}"},
            }
        ],
    }
    if "select" in profile:
        select_id = entity_ids[profile["select"]]
        actions["set_mode"] = [
            {
                "action": "select.select_option",
                "target": {ATTR_ENTITY_ID: select_id},
                "data": {"option": "{{ mode }}"},
            }
        ]
    return actions


def _xiaomi_fan_number_profile(
    entity_ids: list[str],
    states: list,
) -> tuple[int, int] | None:
    """Return source indexes for a Xiaomi-style fan plus speed number."""
    if len(entity_ids) != 2:
        return None
    fan_indexes = [
        index
        for index, entity_id in enumerate(entity_ids)
        if entity_id.startswith("fan.")
    ]
    number_indexes = [
        index
        for index, entity_id in enumerate(entity_ids)
        if entity_id.split(".", 1)[0] in {"input_number", "number"}
    ]
    if len(fan_indexes) != 1 or len(number_indexes) != 1:
        return None
    # Selecting a speed number establishes its role independently of whether
    # the fan advertises a manual preset. Reads must work in every mode.
    return fan_indexes[0], number_indexes[0]


def _finite_source_number(value: Any) -> float | None:
    """Return a finite source capability value or unknown."""
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _fan_number_speed_kind(number_entity_id: str, number_state) -> str:
    """Classify a separate fan-speed number as percent, level, or RPM."""
    attributes = number_state.attributes
    unit = str(attributes.get(CONF_UNIT_OF_MEASUREMENT, "")).strip().lower()
    identity = " ".join(
        (
            number_entity_id,
            str(attributes.get(ATTR_FRIENDLY_NAME, "")),
            unit,
        )
    ).lower()
    minimum = _finite_source_number(attributes.get("min"))
    maximum = _finite_source_number(attributes.get("max"))

    if unit in {"%", "percent", "percentage"}:
        return "percentage"
    if (
        unit in {"rpm", "r/min", "rev/min"}
        or re.search(r"(^|[^a-z])rpm([^a-z]|$)", identity)
    ):
        return "rpm"
    if minimum == 0 and maximum == 100:
        return "percentage"
    if maximum is not None and maximum > 100:
        return "rpm"
    return "level"


def _xiaomi_fan_speed_count_template(
    number_entity_id: str,
    speed_kind: str,
) -> str:
    """Build a fan speed-count helper appropriate for the number's scale."""
    if speed_kind == "rpm":
        # RPM ranges often contain thousands of integer values. Exposing every
        # RPM as a discrete fan speed makes HA's percentage step unusably tiny.
        return "{{ 100 }}"
    minimum = f"state_attr({number_entity_id!r}, 'min') | float(0)"
    maximum = f"state_attr({number_entity_id!r}, 'max') | float(100)"
    step = f"state_attr({number_entity_id!r}, 'step') | float(1)"
    if speed_kind == "percentage":
        return (
            "{% set step = " + step + " %}"
            "{{ ([1, (100 / step) | round(0) | int] | max) if 0 < step < 1e100 else 100 }}"
        )
    return (
        "{% set minimum = " + minimum + " %}"
        "{% set maximum = " + maximum + " %}"
        "{% set step = " + step + " %}"
        "{{ ((((maximum - minimum) / step) | round(0, 'floor') | int) + 1) "
        "if 0 < step < 1e100 and -1e100 < minimum <= maximum < 1e100 else 100 }}"
    )


def _fan_reported_percentage_prefix(entity_id: str, rpm_number_id: str | None = None) -> str:
    """Read actual speed in every preset; only normalize RPM with a known range."""
    maximum = (
        f"state_attr({rpm_number_id!r}, 'max')" if rpm_number_id
        else f"state_attr({entity_id!r}, 'max_rpm') or state_attr({entity_id!r}, 'max_motor_speed')"
    )
    minimum = f"state_attr({rpm_number_id!r}, 'min')" if rpm_number_id else "0"
    return (
        f"{{% set reported_raw = state_attr({entity_id!r}, 'percentage') %}}"
        "{% set reported = reported_raw | float(none) if reported_raw is not boolean else none %}"
        "{% if reported is none or not 0 <= reported <= 100 %}"
        f"{{% set rpm_raw = state_attr({entity_id!r}, 'motor_speed') %}}"
        "{% set rpm = rpm_raw | float(none) if rpm_raw is not boolean else none %}"
        f"{{% if rpm is none %}}{{% set rpm_raw = state_attr({entity_id!r}, 'rpm') %}}"
        "{% set rpm = rpm_raw | float(none) if rpm_raw is not boolean else none %}{% endif %}"
        f"{{% set upper_raw = ({maximum}) %}}"
        f"{{% set lower_raw = ({minimum}) %}}"
        "{% set upper = upper_raw | float(0) if upper_raw is not boolean else 0 %}"
        "{% set lower = lower_raw | float(0) if lower_raw is not boolean else -1 %}"
        "{% if not (0 <= lower < upper < 1e100) %}"
        f"{{% set upper_raw = state_attr({entity_id!r}, 'max_rpm') or state_attr({entity_id!r}, 'max_motor_speed') %}}"
        "{% set upper = upper_raw | float(0) if upper_raw is not boolean else 0 %}"
        "{% set lower = 0 %}{% endif %}"
        "{% set reported = none %}"
        "{% if rpm is not none and 0 <= rpm < 1e100 and 0 <= lower < upper < 1e100 %}"
        "{% set reported = 0 if rpm == 0 else "
        "([1, [100, 1 + (rpm - lower) * 99 / (upper - lower)] | min] | max) | round(0) | int %}"
        "{% endif %}{% endif %}"
        f"{{% if is_state({entity_id!r}, 'off') %}}{{% set reported = 0 %}}"
        f"{{% elif states({entity_id!r}) in ['unknown', 'unavailable'] %}}"
        "{% set reported = none %}{% endif %}"
    )


def _xiaomi_fan_percentage_template(
    fan_entity_id: str,
    number_entity_id: str,
    speed_kind: str,
) -> str:
    """Read the selected speed number in every mode, falling back to the fan."""
    prefix = (
        "{% set raw = states(" + repr(number_entity_id) + ") | float(none) %}"
        f"{{% set minimum_raw = state_attr({number_entity_id!r}, 'min') %}}"
        f"{{% set maximum_raw = state_attr({number_entity_id!r}, 'max') %}}"
        f"{{% set step_raw = state_attr({number_entity_id!r}, 'step') %}}"
        "{% set minimum = minimum_raw | float(none) if minimum_raw is not boolean else none %}"
        "{% set maximum = maximum_raw | float(none) if maximum_raw is not boolean else none %}"
        "{% set step = step_raw | float(none) if step_raw is not boolean else none %}"
    )
    prefix = _fan_reported_percentage_prefix(
        fan_entity_id, number_entity_id if speed_kind == "rpm" else None
    ) + prefix
    prefix += f"{{% set running = is_state({fan_entity_id!r}, 'on') %}}"
    prefix += (
        "{% set use_number = running and raw is not none and 0 <= raw < 1e100 %}"
        "{% set valid_range = minimum is not none and maximum is not none "
        "and 0 <= minimum <= maximum < 1e100 %}"
    )
    fallback = "reported"
    if speed_kind == "percentage":
        return prefix + "{{ raw | round(0) | int if use_number and raw <= 100 else reported }}"
    elif speed_kind == "rpm":
        normalized = (
            "0 if raw == 0 else 1 if raw <= minimum else "
            "(100 if raw >= maximum else "
            "(1 + ((raw - minimum) * 99 / (maximum - minimum))) | round(0) | int)"
        )
    else:
        normalized = (
            "{% if use_number and valid_range and step is not none and 0 < step < 1e100 %}"
            "{% set count = (((maximum - minimum) / step) | round(0, 'floor') | int) + 1 %}"
            "{% set index = (((raw - minimum) / step) | round(0) | int) + 1 %}"
            "{{ 0 if raw == 0 and minimum > 0 else ([1, [count, index] | min] | max) * 100 / count "
            "}}{% else %}{{ " + fallback + " }}{% endif %}"
        )
        return prefix + normalized
    return (
        prefix + "{{ (" + normalized + ") if use_number "
        "and valid_range and maximum > minimum else " + fallback + " }}"
    )


def _xiaomi_fan_number_value_template(
    number_entity_id: str,
    speed_kind: str,
) -> str:
    """Convert a requested HA fan percentage back to the source number scale."""
    prefix = (
        "{% set requested = [0, [100, percentage | float(0)] | min] | max %}"
        "{% set minimum = state_attr("
        + repr(number_entity_id)
        + ", 'min') | float(0) %}"
        "{% set maximum = state_attr("
        + repr(number_entity_id)
        + ", 'max') | float(100) %}"
        "{% set step = state_attr(" + repr(number_entity_id) + ", 'step') | float(1) %}"
        "{% if -1e100 < minimum <= maximum < 1e100 and 0 < step < 1e100 %}"
    )
    if speed_kind == "percentage":
        raw = "requested"
    elif speed_kind == "rpm":
        raw = "minimum if requested <= 1 else minimum + ((requested - 1) * (maximum - minimum) / 99)"
    else:
        raw = (
            "minimum + (((((requested * ((((maximum - minimum) / step) | round(0, 'floor') | int) + 1) "
            "/ 100) - 1) | round(0) | int)) * step)"
        )
    return (
        prefix + "{% set raw = " + raw + " %}"
        "{% set count = ((maximum - minimum) / step) | round(0, 'floor') | int %}"
        "{% set index = [0, [count, (((raw - minimum) / step) + 0.5) | int] | min] | max %}"
        "{{ minimum + index * step }}{% else %}{{ none }}{% endif %}"
    )


def _xiaomi_fan_command_actions(
    fan_entity_id: str,
    number_entity_id: str,
    speed_kind: str,
    actions: Mapping[str, Any],
) -> dict[str, Any]:
    """Select an advertised manual mode before writing its speed number."""
    result = dict(actions)
    number_domain = number_entity_id.split(".", 1)[0]
    choose: dict[str, Any] = {
        "choose": [
            {
                "conditions": (
                    "{{ percentage | float(0) > 0 }}"
                ),
                "sequence": [
                    {"choose": [{
                        "conditions": (
                            f"{{% set minimum = state_attr({number_entity_id!r}, 'min') %}}"
                            f"{{% set maximum = state_attr({number_entity_id!r}, 'max') %}}"
                            f"{{% set step = state_attr({number_entity_id!r}, 'step') %}}"
                            f"{{{{ states({number_entity_id!r}) in ['unknown', 'unavailable'] "
                            "or minimum is boolean or maximum is boolean or step is boolean "
                            "or not (-1e100 < minimum | float(-1e100) <= maximum | float(1e100) < 1e100) "
                            "or not (0 < step | float(0) < 1e100) }}"
                        ),
                        "sequence": [{"stop": "Fan speed number is unavailable or has an invalid range", "error": True}],
                    }]},
                    {"choose": [{
                        "conditions": f"{{{{ is_state({fan_entity_id!r}, 'off') }}}}",
                        "sequence": [{"action": "fan.turn_on", "target": {ATTR_ENTITY_ID: fan_entity_id}}],
                    }]},
                    *_fan_manual_preset_actions(fan_entity_id),
                    {
                        "action": f"{number_domain}.set_value",
                        "target": {ATTR_ENTITY_ID: number_entity_id},
                        "data": {
                            "value": _xiaomi_fan_number_value_template(
                                number_entity_id,
                                speed_kind,
                            )
                        },
                    }
                ],
            }
        ],
    }
    turn_off = result.get("turn_off")
    if isinstance(turn_off, list) and turn_off:
        choose["choose"].append(
            {
                "conditions": "{{ percentage | float(0) == 0 }}",
                "sequence": turn_off,
            }
        )
    existing = result.get("set_percentage")
    if isinstance(existing, list) and existing:
        choose["default"] = existing
    result["set_percentage"] = [choose]
    if isinstance(result.get("turn_on"), list):
        result["turn_on"] = [{
            "choose": [{
                "conditions": "{{ not preset_mode | default(none) and percentage is defined and percentage is not none }}",
                "sequence": [choose],
            }],
            "default": result["turn_on"],
        }]
    return result


def _fan_manual_preset_prefix(entity_id: str) -> str:
    """Use the same conservative preset catalog as the native fan at runtime."""
    return (
        f"{{% set modes = state_attr({entity_id!r}, 'preset_modes') %}}"
        f"{{% set current = state_attr({entity_id!r}, 'preset_mode') %}}"
        f"{{% set priorities = {MANUAL_PRESET_PRIORITY!r} %}}"
        "{% set selection = namespace(mode=none, rank=99) %}"
        "{% if modes is sequence and modes is not string and modes is not mapping %}"
        "{% for candidate in modes if candidate is string %}"
        "{% set key = candidate | trim | lower | regex_replace('[\\\\s_-]+', ' ') %}"
        "{% if key in priorities %}"
        "{% set rank = -1 if candidate == current else priorities[key] %}"
        "{% if rank < selection.rank %}"
        "{% set selection.mode = candidate %}{% set selection.rank = rank %}"
        "{% endif %}{% endif %}{% endfor %}{% endif %}"
        "{% set manual = selection.mode %}"
    )


def _fan_manual_preset_actions(
    entity_id: str, requested: str = "percentage | default(0) | float(0)",
    *, respect_preset: bool = True,
) -> list[dict[str, Any]]:
    """Switch only for positive explicit speed requests, never for power-off."""
    prefix = _fan_manual_preset_prefix(entity_id)
    return [{"alias": "Virtual Layer: select manual fan preset", "choose": [{
        "conditions": prefix + "{{ (" + requested + ") > 0 "
        + ("and (command | default('') != 'turn_on' or not preset_mode | default(none)) " if respect_preset else "")
        +
        f"and manual is not none and manual != state_attr({entity_id!r}, 'preset_mode') }}}}",
        "sequence": [{
            "action": "fan.set_preset_mode",
            "target": {ATTR_ENTITY_ID: entity_id},
            "data": prefix + "{% set preset_command_data = {'preset_mode': manual} %}{{ preset_command_data }}",
        }],
    }]}]


def _fan_manual_actions(sequence) -> list[dict[str, Any]]:
    """Extract only our marked mode switches, never arbitrary choose actions."""
    if not isinstance(sequence, list):
        return []
    return [step for step in sequence if isinstance(step, dict)
            and step.get("alias") == "Virtual Layer: select manual fan preset"]


def _fan_service_actions(sequence, service):
    """Visit service steps inside generated fan preset guards."""
    for step in sequence if isinstance(sequence, list) else []:
        if not isinstance(step, dict):
            continue
        if step.get("action", step.get("service")) == service:
            yield step
        for choice in step.get("choose", []):
            if isinstance(choice, dict):
                yield from _fan_service_actions(choice.get("sequence"), service)
        yield from _fan_service_actions(step.get("default"), service)


def _set_fan_source_action_data(action, data):
    """Retain preset resolution when a Matter helper changes speed payloads."""
    current = action.get("data")
    if isinstance(current, str) and "{% set fan_command_data =" in current:
        source = action["target"][ATTR_ENTITY_ID]
        data = source_preset_action({**action, "data": data}, source)["choose"][0]["sequence"][0]["data"]
    action["data"] = data


def _xiaomi_fan_availability_template(
    fan_entity_id: str,
    number_entity_id: str,
) -> str:
    """Keep power and presets available while missing speed falls back to fan."""
    return f"{{{{ states({fan_entity_id!r}) not in ['unknown', 'unavailable'] }}}}"


def _boiler_mode_template(climate_entity_id: str) -> str:
    """Map a boiler source to the two virtual HVAC modes."""
    return (
        "{{ 'heat' if states(" + repr(climate_entity_id) + ") == 'heat' else 'off' }}"
    )


def _boiler_mode_action_sequence(
    climate_entity_id: str,
    hot_water_switch_id: str | None,
    hvac_mode: str,
    *,
    off_hvac_mode: str = "fan_only",
) -> list[dict[str, Any]]:
    """Build the source actions for one boiler HVAC mode."""
    sequence = []
    if hot_water_switch_id:
        sequence.append(
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: hot_water_switch_id},
            }
        )
    source_hvac_mode = off_hvac_mode if hvac_mode == "off" else hvac_mode
    sequence.append(
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: climate_entity_id},
            "data": {"hvac_mode": source_hvac_mode},
        }
    )
    return sequence


def _boiler_command_actions(
    climate_entity_id: str,
    climate_state,
    hot_water_switch_id: str | None,
    boiler_temperature_calibration_template: str | None = None,
) -> dict[str, Any]:
    """Build editable command actions for a heat/off boiler alias."""
    boiler_modes = {
        str(mode).strip().lower()
        for mode in climate_state.attributes.get("hvac_modes", ())
        if str(mode).strip()
    }
    # Prefer fan_only for a boiler's room-heating standby state.  If the raw
    # integration lacks it, auto is the next safe choice; virtual boiler
    # aliases that expose only off/heat retain their own off command.
    off_hvac_mode = next(
        (mode for mode in ("fan_only", "auto", "off") if mode in boiler_modes),
        "off",
    )
    heat_sequence = _boiler_mode_action_sequence(
        climate_entity_id,
        hot_water_switch_id,
        "heat",
    )
    off_sequence = _boiler_mode_action_sequence(
        climate_entity_id,
        hot_water_switch_id,
        "off",
        off_hvac_mode=off_hvac_mode,
    )
    set_hvac_mode = [
        {
            "choose": [
                {
                    "conditions": "{{ hvac_mode == 'heat' }}",
                    "sequence": heat_sequence,
                },
                {
                    "conditions": "{{ hvac_mode == 'off' }}",
                    "sequence": off_sequence,
                },
            ],
        }
    ]

    actions = {
        "set_hvac_mode": set_hvac_mode,
        "turn_on": heat_sequence,
        "turn_off": off_sequence,
    }
    if climate_state.attributes.get("temperature") is not None:
        minimum = f"state_attr({climate_entity_id!r}, 'min_temp') | float(7)"
        maximum = f"state_attr({climate_entity_id!r}, 'max_temp') | float(35)"
        temperature_condition = (
            "{{ temperature is number }}"
            if boiler_temperature_calibration_template
            else (
                "{{ temperature is number and temperature >= ("
                + minimum
                + ") and temperature <= ("
                + maximum
                + ") }}"
            )
        )
        temperature_data = (
            _source_command_data_template(
                "climate", "set_temperature", climate_entity_id
            )
            or "{{ command_data }}"
        )
        temperature_sequence = []
        if hot_water_switch_id:
            temperature_sequence.append(
                {
                    "action": "switch.turn_on",
                    "target": {ATTR_ENTITY_ID: hot_water_switch_id},
                }
            )
        temperature_sequence.append(
            {
                "action": "climate.set_temperature",
                "target": {ATTR_ENTITY_ID: climate_entity_id},
                "data": temperature_data,
            }
        )
        actions["set_temperature"] = [
            {
                "choose": [
                    {
                        "conditions": temperature_condition,
                        "sequence": temperature_sequence,
                    },
                ],
            }
        ]
    if boiler_temperature_calibration_template:
        _apply_boiler_temperature_calibration(
            actions,
            climate_entity_id,
            boiler_temperature_calibration_template,
        )
    return actions


_SOURCE_COMMAND_FEATURES = {
    ("alarm_control_panel", "alarm_arm_home"): AlarmControlPanelEntityFeature.ARM_HOME,
    ("alarm_control_panel", "alarm_arm_away"): AlarmControlPanelEntityFeature.ARM_AWAY,
    ("alarm_control_panel", "alarm_arm_night"): AlarmControlPanelEntityFeature.ARM_NIGHT,
    ("alarm_control_panel", "alarm_arm_vacation"): AlarmControlPanelEntityFeature.ARM_VACATION,
    ("alarm_control_panel", "alarm_arm_custom_bypass"): AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS,
    ("alarm_control_panel", "alarm_trigger"): AlarmControlPanelEntityFeature.TRIGGER,
    ("camera", "turn_off"): CameraEntityFeature.ON_OFF,
    ("camera", "turn_on"): CameraEntityFeature.ON_OFF,
    ("climate", "set_fan_mode"): ClimateEntityFeature.FAN_MODE,
    ("climate", "set_humidity"): ClimateEntityFeature.TARGET_HUMIDITY,
    ("climate", "set_preset_mode"): ClimateEntityFeature.PRESET_MODE,
    ("climate", "set_swing_horizontal_mode"): (
        ClimateEntityFeature.SWING_HORIZONTAL_MODE
    ),
    ("climate", "set_swing_mode"): ClimateEntityFeature.SWING_MODE,
    ("climate", "set_temperature"): (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    ),
    ("climate", "turn_off"): ClimateEntityFeature.TURN_OFF,
    ("climate", "turn_on"): ClimateEntityFeature.TURN_ON,
    ("cover", "close_cover"): CoverEntityFeature.CLOSE,
    ("cover", "close_cover_tilt"): CoverEntityFeature.CLOSE_TILT,
    ("cover", "open_cover"): CoverEntityFeature.OPEN,
    ("cover", "open_cover_tilt"): CoverEntityFeature.OPEN_TILT,
    ("cover", "set_cover_position"): CoverEntityFeature.SET_POSITION,
    ("cover", "set_cover_tilt_position"): CoverEntityFeature.SET_TILT_POSITION,
    ("cover", "stop_cover"): CoverEntityFeature.STOP,
    ("cover", "stop_cover_tilt"): CoverEntityFeature.STOP_TILT,
    ("fan", "oscillate"): FanEntityFeature.OSCILLATE,
    ("fan", "set_direction"): FanEntityFeature.DIRECTION,
    ("fan", "set_percentage"): FanEntityFeature.SET_SPEED,
    ("fan", "set_preset_mode"): FanEntityFeature.PRESET_MODE,
    ("fan", "turn_off"): FanEntityFeature.TURN_OFF,
    ("fan", "turn_on"): FanEntityFeature.TURN_ON,
    ("humidifier", "set_mode"): HumidifierEntityFeature.MODES,
    ("lawn_mower", "dock"): LawnMowerEntityFeature.DOCK,
    ("lawn_mower", "pause"): LawnMowerEntityFeature.PAUSE,
    ("lawn_mower", "start_mowing"): LawnMowerEntityFeature.START_MOWING,
    ("lock", "open"): LockEntityFeature.OPEN,
    ("media_player", "media_pause"): MediaPlayerEntityFeature.PAUSE,
    ("media_player", "media_play"): MediaPlayerEntityFeature.PLAY,
    ("media_player", "media_next_track"): MediaPlayerEntityFeature.NEXT_TRACK,
    ("media_player", "media_previous_track"): MediaPlayerEntityFeature.PREVIOUS_TRACK,
    ("media_player", "media_stop"): MediaPlayerEntityFeature.STOP,
    ("media_player", "mute_volume"): MediaPlayerEntityFeature.VOLUME_MUTE,
    ("media_player", "select_source"): MediaPlayerEntityFeature.SELECT_SOURCE,
    ("media_player", "select_sound_mode"): (MediaPlayerEntityFeature.SELECT_SOUND_MODE),
    ("media_player", "set_repeat"): MediaPlayerEntityFeature.REPEAT_SET,
    ("media_player", "set_shuffle"): MediaPlayerEntityFeature.SHUFFLE_SET,
    ("media_player", "set_volume_level"): MediaPlayerEntityFeature.VOLUME_SET,
    ("media_player", "turn_off"): MediaPlayerEntityFeature.TURN_OFF,
    ("media_player", "turn_on"): MediaPlayerEntityFeature.TURN_ON,
    ("media_player", "volume_down"): MediaPlayerEntityFeature.VOLUME_STEP,
    ("media_player", "volume_up"): MediaPlayerEntityFeature.VOLUME_STEP,
    ("siren", "turn_off"): SirenEntityFeature.TURN_OFF,
    ("siren", "turn_on"): SirenEntityFeature.TURN_ON,
    ("update", "install"): UpdateEntityFeature.INSTALL,
    ("vacuum", "clean_spot"): VacuumEntityFeature.CLEAN_SPOT,
    ("vacuum", "locate"): VacuumEntityFeature.LOCATE,
    ("vacuum", "pause"): VacuumEntityFeature.PAUSE,
    ("vacuum", "return_to_base"): VacuumEntityFeature.RETURN_HOME,
    ("vacuum", "send_command"): VacuumEntityFeature.SEND_COMMAND,
    ("vacuum", "set_fan_speed"): VacuumEntityFeature.FAN_SPEED,
    ("vacuum", "start"): VacuumEntityFeature.START,
    ("vacuum", "stop"): VacuumEntityFeature.STOP,
    ("valve", "close_valve"): ValveEntityFeature.CLOSE,
    ("valve", "open_valve"): ValveEntityFeature.OPEN,
    ("valve", "set_valve_position"): ValveEntityFeature.SET_POSITION,
    ("valve", "stop_valve"): ValveEntityFeature.STOP,
    ("water_heater", "set_operation_mode"): (WaterHeaterEntityFeature.OPERATION_MODE),
    ("water_heater", "set_temperature"): (WaterHeaterEntityFeature.TARGET_TEMPERATURE),
    ("water_heater", "turn_away_mode_off"): WaterHeaterEntityFeature.AWAY_MODE,
    ("water_heater", "turn_away_mode_on"): WaterHeaterEntityFeature.AWAY_MODE,
    ("water_heater", "turn_off"): WaterHeaterEntityFeature.ON_OFF,
    ("water_heater", "turn_on"): WaterHeaterEntityFeature.ON_OFF,
}

_SOURCE_COMMAND_CAPABILITY_ATTRIBUTES = {
    ("climate", "set_fan_mode"): ("fan_modes",),
    ("climate", "set_preset_mode"): ("preset_modes",),
    ("climate", "set_swing_horizontal_mode"): ("swing_horizontal_modes",),
    ("climate", "set_swing_mode"): ("swing_modes",),
    ("fan", "set_preset_mode"): ("preset_modes",),
    ("humidifier", "set_mode"): ("available_modes", "modes"),
    ("media_player", "select_sound_mode"): ("sound_mode_list",),
    ("media_player", "select_source"): ("source_list",),
    ("vacuum", "set_fan_speed"): ("fan_speed_list",),
    ("water_heater", "set_operation_mode"): ("operation_list",),
}

_SOURCE_STEPPED_COMMANDS = {
    ("climate", "set_humidity"): (
        "humidity",
        "min_humidity",
        "max_humidity",
        "target_humidity_step",
        0,
        100,
        1,
    ),
    ("climate", "set_temperature"): (
        "temperature",
        "min_temp",
        "max_temp",
        "target_temp_step",
        7,
        35,
        1,
    ),
    ("humidifier", "set_humidity"): (
        "humidity",
        "min_humidity",
        "max_humidity",
        "target_humidity_step",
        0,
        100,
        1,
    ),
    ("media_player", "set_volume_level"): (
        "volume_level",
        None,
        None,
        "volume_step",
        0,
        1,
        0.05,
    ),
    ("number", "set_native_value"): (
        "value",
        "min",
        "max",
        "step",
        0,
        100,
        1,
    ),
    ("water_heater", "set_temperature"): (
        "temperature",
        "min_temp",
        "max_temp",
        "target_temp_step",
        7,
        35,
        1,
    ),
}


def _source_command_data_template(
    platform: str,
    command: str,
    entity_id: str,
) -> str | None:
    """Return a dynamic payload fixer for a source's advertised value grid."""
    if platform == "fan" and command in {"set_percentage", "turn_on"}:
        step = f"state_attr({entity_id!r}, 'percentage_step') | float(1)"
        return (
            "{% set requested = command_data.get('percentage') %}"
            "{% set step = " + step + " %}"
            "{% if requested is number and step > 0 and requested > 0 %}"
            "{% set fixed = [100, (((requested / step) + 0.5) | int) * step] | min %}"
            "{% set fixed = [step, fixed] | max %}"
            "{{ dict(command_data, percentage=(fixed | round(0) | int)) }}"
            "{% else %}{{ command_data }}{% endif %}"
        )

    spec = _SOURCE_STEPPED_COMMANDS.get((platform, command))
    if spec is None:
        return None
    field, min_attr, max_attr, step_attr, default_min, default_max, default_step = spec
    minimum = (
        f"state_attr({entity_id!r}, {min_attr!r}) | float({default_min!r})"
        if min_attr
        else repr(default_min)
    )
    maximum = (
        f"state_attr({entity_id!r}, {max_attr!r}) | float({default_max!r})"
        if max_attr
        else repr(default_max)
    )
    step = f"state_attr({entity_id!r}, {step_attr!r}) | float({default_step!r})"
    return (
        f"{{% set requested = command_data.get({field!r}) %}}"
        f"{{% set minimum = {minimum} %}}"
        f"{{% set maximum = {maximum} %}}"
        f"{{% set step = {step} %}}"
        "{% if requested is number and step > 0 and maximum >= minimum %}"
        "{% set bounded = [minimum, [maximum, requested] | min] | max %}"
        "{% set fixed = minimum + (((((bounded - minimum) / step) + 0.5) | int) * step) %}"
        "{% set fixed = [minimum, [maximum, fixed] | min] | max %}"
        f"{{{{ dict(command_data, {field}=fixed) }}}}"
        "{% else %}{{ command_data }}{% endif %}"
    )


def _source_supports_command(
    state,
    required_features,
    capability_attributes: tuple[str, ...] = (),
) -> bool:
    """Return whether a source state advertises a required command feature."""
    raw_features = state.attributes.get("supported_features", 0)
    if isinstance(raw_features, bool):
        return False
    try:
        supported_features = int(raw_features)
    except (TypeError, ValueError, OverflowError):
        return False
    if not supported_features & int(required_features):
        return False
    if not capability_attributes:
        return True
    return any(
        bool(state.attributes.get(attribute)) for attribute in capability_attributes
    )


def _source_command_actions(
    platform: str,
    entity_ids: list[str],
    states: list,
) -> dict[str, Any]:
    """Build editable pass-through actions for compatible source entities."""
    actions = {}
    if platform == "text" and entity_ids and all(
        entity_id.split(".", 1)[0] in {"text", "input_text"}
        for entity_id in entity_ids
    ):
        return {"set_value": [
            {"action": f"{entity_id.split('.', 1)[0]}.set_value",
             "target": {ATTR_ENTITY_ID: entity_id},
             "data": {"value": "{{ value }}"}}
            for entity_id in entity_ids
        ]}
    if len(entity_ids) == 1:
        source_entity_id = entity_ids[0]
        source_platform = source_entity_id.split(".", 1)[0]
        if (
            source_platform != platform
            and source_platform in CROSS_DOMAIN_POWER_SOURCE_DOMAINS
            and platform in CROSS_DOMAIN_POWER_TARGET_DOMAINS
        ):
            for command in ("turn_off", "turn_on"):
                if command not in VIRTUAL_ENTITY_COMMANDS.get(platform, ()):
                    continue
                actions[command] = [
                    {
                        "action": f"{source_platform}.{command}",
                        "target": {ATTR_ENTITY_ID: source_entity_id},
                    }
                ]
            return actions
    for command in sorted(VIRTUAL_ENTITY_COMMANDS.get(platform, ())):
        key = (platform, command)
        if key in VIRTUAL_ENTITY_NON_SERVICE_COMMANDS:
            continue
        required_features = _SOURCE_COMMAND_FEATURES.get(key)
        capability_attributes = _SOURCE_COMMAND_CAPABILITY_ATTRIBUTES.get(key, ())
        choice_command = key in MODE_COMMANDS and (
            required_features is None or any(
                entity_id.startswith(f"{platform}.") and _source_supports_command(
                    state, required_features, capability_attributes
                ) for entity_id, state in zip(entity_ids, states, strict=True)
            )
        )
        # A fan's power services are usable independently of its optional
        # speed/preset capabilities.  Some Xiaomi Home devices publish those
        # optional feature bits while their TURN_ON/TURN_OFF bits are absent
        # or only arrive after the entity has initialized.  Do not create a
        # virtual fan that advertises power control but has no source action
        # to carry it out.  The source must still be a same-domain fan; this
        # does not loosen feature checks for optional fan commands.
        power_command = platform == "fan" and command in {"turn_off", "turn_on"}
        source_entities = list(
            dict.fromkeys(
                entity_id
                for entity_id, state in zip(entity_ids, states, strict=True)
                if entity_id.startswith(f"{platform}.")
                and (
                    power_command
                    or choice_command
                    or
                    required_features is None
                    or _source_supports_command(
                        state,
                        required_features,
                        capability_attributes,
                    )
                )
            )
        )
        if not source_entities:
            continue
        service = VIRTUAL_ENTITY_PROXY_SERVICE_OVERRIDES.get(key, command)
        fixed_data = {
            entity_id: _source_command_data_template(platform, command, entity_id)
            for entity_id in source_entities
        }
        if key in MODE_COMMANDS and platform != "fan":
            field, _attributes = MODE_COMMANDS[key]
            actions[command] = [source_mode_action(platform, command, {
                "action": f"{platform}.{service}",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": {field: "{{ " + field + " }}"},
            }, entity_id) for entity_id in source_entities]
            continue
        if platform == "fan" and command == "set_preset_mode":
            actions[command] = [source_preset_action({
                "action": "fan.set_preset_mode",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": "{{ command_data }}",
            }, entity_id) for entity_id in source_entities]
            continue
        if any(fixed_data.values()):
            actions[command] = [
                {
                    "action": f"{platform}.{service}",
                    "target": {ATTR_ENTITY_ID: entity_id},
                    "data": fixed_data[entity_id] or "{{ command_data }}",
                }
                for entity_id in source_entities
            ]
            if platform == "fan" and command == "turn_on":
                actions[command] = [
                    source_preset_action(action, entity_id)
                    for entity_id, action in zip(source_entities, actions[command], strict=True)
                ]
            elif key in SOURCE_MODE_COMMANDS:
                actions[command] = [
                    source_mode_action(platform, command, action, entity_id)
                    for entity_id, action in zip(source_entities, actions[command], strict=True)
                ]
            if platform == "fan" and command in {"set_percentage", "turn_on"}:
                actions[command] = [
                    step
                    for entity_id, action in zip(source_entities, actions[command], strict=True)
                    for step in [
                        *(_fan_manual_preset_actions(entity_id) if any(
                            source_id == entity_id and manual_preset_mode(state.attributes.get("preset_modes"))
                            for source_id, state in zip(entity_ids, states, strict=True)
                        ) else []),
                        action,
                    ]
                ]
            continue
        target_entity_id: str | list[str]
        if len(source_entities) == 1:
            target_entity_id = source_entities[0]
        else:
            target_entity_id = source_entities
        # Home Assistant action data must be a mapping.  A whole-data template
        # (``"{{ command_data }}"``) used to be accepted, but recent Core
        # versions leave it as a string and reject the service call.  Climate
        # HVAC mode is the most common generated pass-through action and has a
        # single, stable argument, so emit a native data mapping for it.
        command_data: dict[str, str] | str = "{{ command_data }}"
        if (platform, command) == ("climate", "set_hvac_mode"):
            command_data = {"hvac_mode": "{{ hvac_mode }}"}
        actions[command] = [
            {
                "action": f"{platform}.{service}",
                "target": {ATTR_ENTITY_ID: target_entity_id},
                "data": command_data,
            }
        ]
    return actions


def _matter_fan_source_levels(
    hass, entity_ids: Collection[str], platform: str
) -> tuple[int, ...]:
    """Return selectable non-zero fan percentage steps for Matter reduction."""
    if (
        platform != "fan"
        or len(entity_ids) != 1
        or not entity_ids[0].startswith("fan.")
    ):
        return ()
    state = hass.states.get(entity_ids[0])
    if state is None:
        return ()
    try:
        step = float(state.attributes.get("percentage_step", 0))
    except (TypeError, ValueError):
        return ()
    if not step.is_integer() or step <= 0 or step > 100:
        return ()
    values = tuple(range(int(step), 101, int(step)))
    # A one-percent or otherwise large range is a continuous/finely stepped
    # fan, not a device whose physical controls are meaningfully low/medium/
    # high. Do not present a lossy Matter reduction for it.
    return values if 3 < len(values) <= 10 and values[-1] == 100 else ()


def _fan_source_role_choices(
    hass, entity_ids: Collection[str], platform: str
) -> dict[str, tuple[str, ...]]:
    """Return fan sources capable of each composable virtual-fan role."""
    if platform != "fan":
        return {}
    fan_states = [
        (entity_id, hass.states.get(entity_id))
        for entity_id in entity_ids
        if entity_id.startswith("fan.") and hass.states.get(entity_id) is not None
    ]
    if len(fan_states) < 2:
        return {}

    def supports(state, feature, *attributes):
        raw_features = state.attributes.get("supported_features", 0)
        try:
            features = FanEntityFeature(int(raw_features))
        except (TypeError, ValueError, OverflowError):
            features = FanEntityFeature(0)
        return feature in features or any(
            name in state.attributes for name in attributes
        )

    return {
        "main": tuple(entity_id for entity_id, _state in fan_states),
        "speed": tuple(
            entity_id
            for entity_id, state in fan_states
            if supports(
                state, FanEntityFeature.SET_SPEED, "percentage", "percentage_step"
            )
        ),
        "preset": tuple(
            entity_id
            for entity_id, state in fan_states
            if supports(
                state, FanEntityFeature.PRESET_MODE, "preset_mode", "preset_modes"
            )
        ),
        "oscillation": tuple(
            entity_id
            for entity_id, state in fan_states
            if supports(state, FanEntityFeature.OSCILLATE, "oscillating")
        ),
        "direction": tuple(
            entity_id
            for entity_id, state in fan_states
            if supports(
                state, FanEntityFeature.DIRECTION, "current_direction", "direction"
            )
        ),
    }


def _action_targets_entity(action: Any, entity_id: str) -> bool:
    """Return whether a generated action targets an entity directly."""
    if not isinstance(action, Mapping):
        return False
    if any(
        _action_targets_entity(step, entity_id)
        for choice in action.get("choose", [])
        for step in choice.get("sequence", [])
    ):
        return True
    target = action.get("target")
    if not isinstance(target, Mapping):
        return False
    target_ids = target.get(ATTR_ENTITY_ID)
    return target_ids == entity_id or (
        isinstance(target_ids, list) and entity_id in target_ids
    )


def _apply_fan_source_roles(
    defaults: Mapping[str, Any], roles: Mapping[str, str]
) -> dict[str, Any]:
    """Route generated fan commands to the sources selected for each role."""
    result = dict(defaults)
    actions = _parse_command_actions(result.get(CONF_COMMAND_ACTIONS_JSON), "fan")
    command_roles = {
        "turn_on": "main",
        "turn_off": "main",
        "set_percentage": "speed",
        "set_preset_mode": "preset",
        "oscillate": "oscillation",
        "set_direction": "direction",
    }
    for command, role in command_roles.items():
        selected = roles.get(role)
        sequence = actions.get(command)
        # An empty optional role means this virtual fan must not expose a
        # command that falls back to proxying every source entity.
        if not selected:
            actions.pop(command, None)
            continue
        if not isinstance(sequence, list):
            continue
        matching = [step for step in sequence if _action_targets_entity(step, selected)]
        if matching:
            actions[command] = matching
        elif len(sequence) == 1 and isinstance(sequence[0], Mapping):
            step = dict(sequence[0])
            target = step.get("target")
            if isinstance(target, Mapping):
                step["target"] = {**target, ATTR_ENTITY_ID: selected}
                actions[command] = [step]
    result[CONF_COMMAND_ACTIONS_JSON] = _json_default(actions)
    native = _native_template_defaults("fan", result)
    if main := roles.get("main"):
        native["is_on"] = "{{ is_state(" + repr(main) + ", 'on') }}"
    if speed := roles.get("speed"):
        native["percentage"] = _fan_reported_percentage_prefix(speed) + "{{ reported }}"
    else:
        native["speed_count"] = "{{ 0 }}"
        native.pop("percentage", None)
        result["speed_count"] = 0
    if preset := roles.get("preset"):
        native["preset_modes"] = f"{{{{ state_attr({preset!r}, 'preset_modes') | default([], true) }}}}"
        native["preset_mode"] = (
            "{{ state_attr(" + repr(preset) + ", 'preset_mode') or '' }}"
        )
        if roles.get("speed") and "set_percentage" in actions:
            actions["set_percentage"] = [
                *_fan_manual_preset_actions(preset),
                *[step for step in actions["set_percentage"] if step not in _fan_manual_actions(actions["set_percentage"])],
            ]
    else:
        native["preset_modes"] = "{{ [] }}"
        native.pop("preset_mode", None)
        result["modes"] = []
    if oscillation := roles.get("oscillation"):
        native["oscillating"] = (
            "{{ state_attr(" + repr(oscillation) + ", 'oscillating') | bool(false) }}"
        )
    else:
        native.pop("oscillating", None)
        result["oscillate"] = False
    if direction := roles.get("direction"):
        native["current_direction"] = (
            "{{ state_attr("
            + repr(direction)
            + ", 'current_direction') or 'forward' }}"
        )
    else:
        native.pop("current_direction", None)
        result["direction"] = False
    result[CONF_NATIVE_VALUE_TEMPLATES] = native
    result[CONF_COMMAND_ACTIONS_JSON] = _json_default(actions)
    return result


def _fan_source_role_defaults(
    defaults: Mapping[str, Any], choices: Mapping[str, Collection[str]]
) -> dict[str, str]:
    """Restore previously selected role targets from generated actions."""
    actions = _parse_command_actions(defaults.get(CONF_COMMAND_ACTIONS_JSON), "fan")
    role_commands = {
        "main": "turn_on",
        "speed": "set_percentage",
        "preset": "set_preset_mode",
        "oscillation": "oscillate",
        "direction": "set_direction",
    }
    restored: dict[str, str] = {}

    def service_steps(sequence, service):
        for action in sequence if isinstance(sequence, list) else []:
            if not isinstance(action, Mapping) or action in _fan_manual_actions(sequence):
                continue
            if action.get("action", action.get("service")) == service:
                yield action
            # A reduced Matter preset's default still carries the vendor
            # preset source; its canonical branch carries the speed source.
            yield from service_steps(action.get("default"), service)
            for choice in action.get("choose", []):
                if isinstance(choice, Mapping):
                    yield from service_steps(choice.get("sequence"), service)

    for role, command in role_commands.items():
        for action in service_steps(actions.get(command), f"fan.{command}"):
            for candidate in choices.get(role, ()):
                if _action_targets_entity(action, candidate):
                    restored[role] = candidate
                    break
            if role in restored:
                break
    return restored


def _matter_fan_source_level_options(
    hass, entity_ids: Collection[str], platform: str
) -> dict[str, tuple[int, ...]]:
    """Return every combined fan source eligible for 3-level reduction."""
    if platform != "fan":
        return {}
    return {
        entity_id: levels
        for entity_id in entity_ids
        if entity_id.startswith("fan.")
        if (levels := _matter_fan_source_levels(hass, [entity_id], platform))
    }


def _matter_fan_level_templates(
    entity_id: str, low: int, medium: int, high: int
) -> tuple[str, dict[str, Any]]:
    """Build Jinja helpers translating a stepped fan into Matter's 3 speeds."""
    # The reads use midpoint buckets so unselected source steps still have a
    # stable Matter representation. Writes use the selected physical steps.
    percentage = (
        "{% set raw = state_attr(" + repr(entity_id) + ", 'percentage') | float(0) %}"
        "{% if raw <= 0 %}0{% elif raw < "
        + str((low + medium) / 2)
        + " %}33{% elif raw < "
        + str((medium + high) / 2)
        + " %}67{% else %}100{% endif %}"
    )
    requested = (
        "{% set requested = percentage | float(0) %}"
        "{{ 0 if requested <= 0 else "
        + str(low)
        + " if requested <= 33 else "
        + str(medium)
        + " if requested <= 67 else "
        + str(high)
        + " }}"
    )
    # matterbridge-hass exposes a Matter FanModeSequence from HA
    # ``preset_modes`` and sends a controller's Low/Medium/High selection as
    # ``fan.turn_on(preset_mode=...)``.  Advertise those canonical modes for
    # the deliberately reduced profile and route each one back to the chosen
    # physical percentage.  Without this, the bridge can expose a writable
    # FanMode but Home Assistant rejects its request before the source action
    # gets a chance to run.
    preset_mode = (
        "{% set raw = state_attr(" + repr(entity_id) + ", 'percentage') | float(0) %}"
        "{% if raw <= 0 %}{{ none }}{% elif raw < "
        + str((low + medium) / 2)
        + " %}low{% elif raw < "
        + str((medium + high) / 2)
        + " %}medium{% else %}high{% endif %}"
    )
    preset_percentage = (
        "{{ "
        + str(low)
        + " if preset_mode == 'low' else "
        + str(medium)
        + " if preset_mode == 'medium' else "
        + str(high)
        + " }}"
    )
    actions = {
        "set_percentage": [
            {
                "action": "fan.set_percentage",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": {"percentage": requested},
            }
        ],
        "set_preset_mode": [
            {
                "action": "fan.set_percentage",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": {"percentage": preset_percentage},
            }
        ],
    }
    return percentage, preset_mode, actions


def _matter_fan_turn_on_data_template(low: int, medium: int, high: int) -> str:
    """Map an optional turn-on percentage without inventing one when absent."""
    return (
        "{% if command_data.get('percentage') is number %}"
        "{% set requested = command_data.get('percentage') | float(0) %}"
        "{{ dict(command_data, percentage=(0 if requested <= 0 else "
        + str(low)
        + " if requested <= 33 else "
        + str(medium)
        + " if requested <= 67 else "
        + str(high)
        + ")) }}"
        "{% else %}{{ command_data }}{% endif %}"
    )


def _matter_fan_turn_on_without_percentage_template() -> str:
    """Keep power actions from sending a speed to a different source fan."""
    return "{{ dict(command_data | dictsort | rejectattr('0', 'eq', 'percentage')) }}"


def _is_onoff_only_fan(state) -> bool:
    """Return whether a source fan has power control but no speed contract."""
    if state is None or any(
        name in state.attributes for name in ("percentage", "percentage_step")
    ):
        return False
    try:
        features = FanEntityFeature(int(state.attributes.get("supported_features", 0)))
    except (TypeError, ValueError, OverflowError):
        return False
    return FanEntityFeature.SET_SPEED not in features


def _apply_matter_fan_onoff_helper(
    defaults: Mapping[str, Any], entity_id: str
) -> dict[str, Any]:
    """Expose an on/off fan as Matter's 0–100% fan control.

    Matter controllers commonly use ``set_percentage`` even for a fan that
    only has an OnOff cluster.  Keep the virtual fan's percentage contract
    usable: zero powers the source off; every non-zero requested value powers
    it on.  Reporting is deliberately 0 or 100 because the source has no
    speed telemetry to preserve.
    """
    result = dict(defaults)
    native = _native_template_defaults("fan", result)
    native.update(
        {
            "speed_count": "{{ 100 }}",
            "percentage": (
                "{% if is_state(" + repr(entity_id) + ", 'on') %}{{ 100 }}"
                "{% elif is_state(" + repr(entity_id) + ", 'off') %}{{ 0 }}"
                "{% else %}{{ none }}{% endif %}"
            ),
        }
    )
    result[CONF_NATIVE_VALUE_TEMPLATES] = native
    result["speed_count"] = 100
    actions = _parse_command_actions(result.get(CONF_COMMAND_ACTIONS_JSON), "fan")
    turn_on = {"action": "fan.turn_on", "target": {ATTR_ENTITY_ID: entity_id}}
    turn_off = {"action": "fan.turn_off", "target": {ATTR_ENTITY_ID: entity_id}}
    if not result.get("modes") or not actions.get("turn_on"):
        actions["turn_on"] = [turn_on]
    actions["turn_off"] = [turn_off]
    actions["set_percentage"] = [
        {
            "choose": [
                {
                    "conditions": "{{ percentage | float(0) > 0 }}",
                    "sequence": [turn_on],
                }
            ],
            "default": [turn_off],
        }
    ]
    result[CONF_COMMAND_ACTIONS_JSON] = _json_default(actions)
    return result


def _apply_matter_fan_percentage_helper(
    defaults: Mapping[str, Any], entity_id: str
) -> dict[str, Any]:
    """Expose a stepped source through Matter's native 0–100% control."""
    result = dict(defaults)
    native = _native_template_defaults("fan", result)
    native.update(
        {
            "speed_count": "{{ 100 }}",
            "percentage": _fan_reported_percentage_prefix(entity_id) + "{{ reported }}",
        }
    )
    result[CONF_NATIVE_VALUE_TEMPLATES] = native
    result["speed_count"] = 100
    percentage_action = {
        "action": "fan.set_percentage",
        "target": {ATTR_ENTITY_ID: entity_id},
        "data": {"percentage": "{{ percentage }}"},
    }
    actions = _parse_command_actions(result.get(CONF_COMMAND_ACTIONS_JSON), "fan")
    actions["set_percentage"] = [
        *_fan_manual_actions(actions.get("set_percentage")),
        percentage_action,
    ]
    turn_on = actions.get("turn_on")
    if isinstance(turn_on, list):
        if any(_action_targets_entity(action, entity_id) for action in turn_on):
            for action in _fan_service_actions(turn_on, "fan.turn_on"):
                if _action_targets_entity(
                    action, entity_id
                ):
                    _set_fan_source_action_data(action, "{{ command_data }}")
        else:
            no_percentage = _matter_fan_turn_on_without_percentage_template()
            for action in _fan_service_actions(turn_on, "fan.turn_on"):
                _set_fan_source_action_data(action, no_percentage)
            turn_on.append(
                {
                    "choose": [
                        {
                            "conditions": "{{ command_data.get('percentage') is number }}",
                            "sequence": actions["set_percentage"],
                        }
                    ],
                }
            )
    elif turn_on is None:
        actions["turn_on"] = [
            {
                "action": "fan.turn_on",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": "{{ command_data }}",
            }
        ]
    result[CONF_COMMAND_ACTIONS_JSON] = _json_default(actions)
    return result


def _apply_matter_fan_level_helper(
    defaults: Mapping[str, Any], entity_id: str, levels: tuple[int, int, int]
) -> dict[str, Any]:
    """Replace fan speed helpers with a selected Matter-compatible profile."""
    low, medium, high = levels
    if not 0 < low < medium < high <= 100:
        raise vol.Invalid("Matter fan levels must be distinct and ascending")
    result = dict(defaults)
    percentage, preset_mode, actions = _matter_fan_level_templates(
        entity_id, low, medium, high
    )
    native = _native_template_defaults("fan", result)
    native.update(
        {
            "speed_count": "{{ 3 }}",
            "percentage": percentage,
            "preset_modes": "{{ ['low', 'medium', 'high'] }}",
            "preset_mode": preset_mode,
        }
    )
    result[CONF_NATIVE_VALUE_TEMPLATES] = native
    # Native templates are applied after setup, but the static value is also
    # needed before the first render and by consumers that inspect config.
    result["speed_count"] = 3
    # Keep source power, oscillation, and direction actions. The reduced
    # Matter profile owns its percentage and canonical preset-mode writes.
    existing_actions = _parse_command_actions(
        result.get(CONF_COMMAND_ACTIONS_JSON), "fan"
    )
    existing_preset_actions = existing_actions.get("set_preset_mode")
    manual_actions = _fan_manual_actions(existing_actions.get("set_percentage"))
    # Canonical low/medium/high are speed writes too. Preserve the selected
    # preset source rather than accidentally switching the speed-only source.
    for switch in manual_actions:
        target = switch["choose"][0]["sequence"][0]["target"][ATTR_ENTITY_ID]
        actions["set_preset_mode"] = [
            *_fan_manual_preset_actions(target, "1", respect_preset=False),
            *actions["set_preset_mode"],
        ]
    actions["set_percentage"] = [*manual_actions, *actions["set_percentage"]]
    existing_actions.update(actions)
    if isinstance(existing_preset_actions, list):
        # A source may also expose vendor-specific presets such as ``eco``.
        # Keep those actions reachable; only the four Matter-standard values
        # are redirected to the selected physical levels.
        existing_actions["set_preset_mode"] = [
            {
                "choose": [
                    {
                        "conditions": (
                            "{{ preset_mode in ['low', 'medium', 'high'] }}"
                        ),
                        "sequence": actions["set_preset_mode"],
                    }
                ],
                "default": existing_preset_actions,
            }
        ]
    turn_on_data = _matter_fan_turn_on_data_template(low, medium, high)
    turn_on = existing_actions.get("turn_on")
    if isinstance(turn_on, list):
        targets_speed_source = any(
            _action_targets_entity(action, entity_id) for action in turn_on
        )
        if targets_speed_source:
            for action in _fan_service_actions(turn_on, "fan.turn_on"):
                if (
                    isinstance(action, dict)
                    and action.get("action") == "fan.turn_on"
                    and _action_targets_entity(action, entity_id)
                ):
                    _set_fan_source_action_data(action, turn_on_data)
        else:
            # A combined fan may use a MIOT entity for power and a Xiaomi Home
            # entity for speed. Turn the main source on without its unsupported
            # percentage argument, then conditionally set the selected speed.
            no_percentage = _matter_fan_turn_on_without_percentage_template()
            for action in _fan_service_actions(turn_on, "fan.turn_on"):
                _set_fan_source_action_data(action, no_percentage)
            turn_on.append(
                {
                    "choose": [
                        {
                            "conditions": "{{ command_data.get('percentage') is number }}",
                            "sequence": actions["set_percentage"],
                        }
                    ],
                }
            )
    elif turn_on is None:
        existing_actions["turn_on"] = [
            {
                "action": "fan.turn_on",
                "target": {ATTR_ENTITY_ID: entity_id},
                "data": turn_on_data,
            }
        ]
    power_actions = [
        {**step, "data": {}}
        for step in _fan_service_actions(existing_actions.get("turn_on", []), "fan.turn_on")
    ]
    existing_actions["turn_on"] = [{
        "choose": [{
            "conditions": "{{ preset_mode | default(none) in ['low', 'medium', 'high'] }}",
            "sequence": [*power_actions, *actions["set_preset_mode"]],
        }],
        "default": existing_actions.get("turn_on", []),
    }]
    result[CONF_COMMAND_ACTIONS_JSON] = _json_default(existing_actions)
    return result


def _reference_entity_defaults(
    hass,
    entity_ids,
    target_platform: str | None = None,
    additional_target_platforms: Collection[str] = (),
    boiler_temperature_calibration_template: str | None = None,
    boiler_temperature_calibration_enabled: bool | None = None,
    *,
    mirror_source: bool = False,
    _legacy_helpers: bool = False,
) -> dict[str, Any]:
    entity_ids = _normalize_reference_entity_ids(entity_ids)
    if not entity_ids:
        return {}

    _validate_mergeable_source_entities(entity_ids, CONF_REFERENCE_ENTITY_ID)

    states = _reference_states(hass, entity_ids)
    source_domains = [entity_id.split(".", 1)[0] for entity_id in entity_ids]
    mirror_source = (
        mirror_source and len(entity_ids) == 1
        and source_domains[0] in VIRTUAL_ENTITY_DOMAINS
        and target_platform in (None, source_domains[0])
    )
    all_boolean = all(
        _source_state_is_boolean(entity_id, state)
        for entity_id, state in zip(entity_ids, states, strict=True)
    )
    number_sources = [
        _source_state_is_number(entity_id, state)
        for entity_id, state in zip(entity_ids, states, strict=True)
    ]
    all_number = all(number_sources) or (
        sum(number_sources) >= 1
        and all(
            is_number
            or (entity_id.startswith("sensor.") and not _source_state_is_known(state))
            for entity_id, state, is_number in zip(
                entity_ids, states, number_sources, strict=True
            )
        )
    )
    all_datetime = _all_source_domains(entity_ids, DATETIME_SOURCE_DOMAINS)
    all_date = _all_source_domains(entity_ids, DATE_SOURCE_DOMAINS)
    all_time = _all_source_domains(entity_ids, TIME_SOURCE_DOMAINS)
    all_enum = _all_source_domains(entity_ids, ENUM_SOURCE_DOMAINS)
    all_location = _all_source_domains(entity_ids, LOCATION_SOURCE_DOMAINS)
    mixed_location_presence = any(
        domain in LOCATION_SOURCE_DOMAINS for domain in source_domains
    ) and any(domain in BOOLEAN_SOURCE_DOMAINS for domain in source_domains)
    all_presence_distance = len(entity_ids) >= 3 and all(
        _source_is_presence_distance(entity_id, state)
        for entity_id, state in zip(entity_ids, states, strict=True)
    )
    boiler_profile = None if mirror_source else _boiler_source_profile(entity_ids, states)
    boiler_air_conditioner_profile = _boiler_air_conditioner_profile(entity_ids, states)
    # New boiler aliases pass setpoints through unless the user explicitly
    # opts into the room-to-water conversion before helper generation.
    boiler_calibration_enabled = (
        False
        if boiler_temperature_calibration_enabled is None
        else bool(boiler_temperature_calibration_enabled)
    )
    boiler_calibration_template = (
        boiler_temperature_calibration_template
        if boiler_temperature_calibration_template is not None
        else DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
    )
    fan_number_profile = _xiaomi_fan_number_profile(entity_ids, states)
    humidifier_component_profile = _humidifier_component_profile(entity_ids)
    presence_or_motion_class = (
        _presence_or_motion_device_class(entity_ids, states)
        if all_boolean and not mirror_source else None
    )
    safety_boolean_sources = (
        _safety_boolean_sources(entity_ids, states)
        if all_boolean and not mirror_source else False
    )
    if boiler_profile is not None or boiler_air_conditioner_profile is not None:
        platform = "climate"
    elif fan_number_profile is not None:
        platform = "fan"
    elif len(entity_ids) > 1 and (
        all_location or mixed_location_presence or all_presence_distance
    ):
        platform = "device_tracker"
    elif len(set(source_domains)) == 1 and source_domains[0] in VIRTUAL_ENTITY_DOMAINS:
        platform = source_domains[0]
    elif all_location or mixed_location_presence or all_presence_distance:
        platform = "device_tracker"
    elif _all_source_domains(entity_ids, {"text", "input_text"}):
        platform = "text"
    elif all_boolean:
        platform = "binary_sensor"
    elif all_datetime:
        platform = "datetime"
    elif all_date:
        platform = "date"
    elif all_time:
        platform = "time"
    elif all_enum:
        platform = "select"
    else:
        platform = "sensor"

    if target_platform is not None:
        allowed_target_platforms = set(_source_target_domains(entity_ids, platform))
        allowed_target_platforms.update(
            candidate
            for candidate in additional_target_platforms
            if candidate in VIRTUAL_ENTITY_DOMAINS
        )
        if target_platform not in allowed_target_platforms:
            raise vol.Invalid("unsupported target entity type")
        platform = target_platform

    first_state = states[0]
    initial_value = REFERENCE_INITIAL_VALUES.get(platform, DEFAULT_ENTITY_VALUE)

    attributes = {}
    if len(states) == 1 and not all_location:
        attributes = {
            name: _json_safe(value)
            for name, value in dict(first_state.attributes).items()
            if name != ATTR_FRIENDLY_NAME
            and name != CONF_ICON
            and name not in TRANSIENT_SOURCE_ATTRIBUTE_NAMES
            and name not in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
        }
    entity_name_states = (
        [states[boiler_profile[0]]]
        if boiler_profile is not None and len(states) > 1
        else [states[fan_number_profile[0]]]
        if fan_number_profile is not None
        else states
    )
    defaults = {
        CONF_DEVICE_NAME: _combined_device_name(hass, entity_ids),
        CONF_ENTITY_NAME: _combined_entity_name(entity_name_states),
        CONF_PLATFORM: platform,
        CONF_INITIAL_VALUE: initial_value,
        CONF_SOURCE_ENTITIES_TEXT: "\n".join(entity_ids),
        CONF_AVAILABILITY_TEMPLATE: (
            "{{ "
            # A virtual entity remains usable while at least one source is
            # responding. Per-source diagnostic attributes retain individual errors.
            + " or ".join(
                f"states({entity_id!r}) not in ['unknown', 'unavailable']"
                for entity_id in entity_ids
            )
            + " }}"
        ),
    }
    # Keep a stable fallback while the source is starting/unavailable and let
    # the generated icon template below follow subsequent source icon changes.
    if source_icon := _source_icon(hass, entity_ids[0], first_state):
        defaults[CONF_ICON] = source_icon
    if platform == "light":
        defaults[CONF_MATTER_LIGHT_TYPE] = _lowest_light_capability(states)
        if len(states) > 1:
            # Do not mark the entire virtual bulb unavailable because one
            # member is asleep, delayed, or temporarily disconnected. The
            # per-source diagnostic attributes retain the individual diagnosis.
            defaults[CONF_AVAILABILITY_TEMPLATE] = (
                "{{ "
                + " or ".join(
                    f"states({entity_id!r}) not in ['unknown', 'unavailable']"
                    for entity_id in entity_ids
                )
                + " }}"
            )
    if fan_number_profile is not None:
        fan_index, number_index = fan_number_profile
        defaults[CONF_AVAILABILITY_TEMPLATE] = _xiaomi_fan_availability_template(
            entity_ids[fan_index],
            entity_ids[number_index],
        )
    elif boiler_air_conditioner_profile is not None:
        boiler_index, air_conditioner_index, hot_water_switch_id = (
            boiler_air_conditioner_profile
        )
        # Either appliance can still provide useful room conditioning.  Do not
        # make an active air conditioner unavailable merely because the boiler
        # is temporarily offline (or vice versa).
        boiler_available = (
            "states("
            + repr(entity_ids[boiler_index])
            + ") not in ['unknown', 'unavailable']"
        )
        if hot_water_switch_id:
            boiler_available += (
                " and states("
                + repr(hot_water_switch_id)
                + ") not in ['unknown', 'unavailable']"
            )
        defaults[CONF_AVAILABILITY_TEMPLATE] = (
            "{{ "
            + boiler_available
            + " or states("
            + repr(entity_ids[air_conditioner_index])
            + ") not in ['unknown', 'unavailable'] }}"
        )
    air_quality_icon = _air_quality_default_icon(
        platform, defaults.get(CONF_ENTITY_NAME), *entity_ids,
        *(state.attributes.get("device_class") for state in states),
        *(state.attributes.get("friendly_name") for state in states),
    )
    if air_quality_icon:
        defaults[CONF_ICON] = air_quality_icon
        # Use the editable static fallback instead of a source icon; a later
        # explicit icon choice must not be masked by this generated helper.
        defaults[CONF_ICON_TEMPLATE] = _literal_template("")
    elif named_icon_helper := _named_icon_helper_template(
        entity_ids, states, defaults[CONF_ENTITY_NAME]
    ):
        defaults[CONF_ICON], defaults[CONF_ICON_TEMPLATE] = named_icon_helper
    elif (
        not any(_source_icon(hass, entity_id, state)
                for entity_id, state in zip(entity_ids, states, strict=True))
        and (stateful_icon := _stateful_icon_helper_template(entity_ids, platform))
    ):
        defaults[CONF_ICON_TEMPLATE] = stateful_icon
    elif boiler_profile is not None:
        climate_entity_id = entity_ids[boiler_profile[0]]
        defaults[CONF_ICON_TEMPLATE] = (
            f"{{{{ state_attr({climate_entity_id!r}, {CONF_ICON!r}) "
            "| default('', true) }}"
        )
    elif fan_number_profile is not None:
        fan_entity_id = entity_ids[fan_number_profile[0]]
        defaults[CONF_ICON_TEMPLATE] = (
            f"{{{{ state_attr({fan_entity_id!r}, {CONF_ICON!r}) "
            "| default('', true) }}"
        )
    elif len(entity_ids) == 1:
        defaults[CONF_ICON_TEMPLATE] = (
            f"{{{{ state_attr({entity_ids[0]!r}, {CONF_ICON!r}) "
            "| default('', true) }}"
        )
    elif entity_ids:
        defaults[CONF_ICON_TEMPLATE] = _source_metadata_template(
            entity_ids, CONF_ICON, ""
        )
    if platform in {"sensor", "number"}:
        metadata_states = [state for state in states if _source_metadata_unit(state)]
        inferred_icon = next(
            (icon for state in metadata_states
             if (icon := _source_icon(hass, state.entity_id, state))),
            None,
        )
        if not inferred_icon:
            unit_icons = {"°C": "mdi:thermometer", "°F": "mdi:thermometer",
                          "K": "mdi:thermometer", "W": "mdi:flash", "kW": "mdi:flash",
                          "Wh": "mdi:lightning-bolt", "kWh": "mdi:lightning-bolt",
                          "V": "mdi:flash", "A": "mdi:current-ac"}
            inferred_icon = next(
                (icon for state in metadata_states
                 if (icon := unit_icons.get(_source_metadata_unit(state)))), None,
            )
        if not inferred_icon:
            for state in metadata_states:
                name = " ".join((state.entity_id, state.name,
                                 str(state.attributes.get("device_class") or ""))).lower()
                for pattern, icon in (
                    (r"humidity|습도", "mdi:water-percent"),
                    (r"battery|배터리", "mdi:battery"),
                    (r"temperature|온도", "mdi:thermometer"),
                    (r"pressure|기압|압력", "mdi:gauge"),
                ):
                    if re.search(pattern, name):
                        inferred_icon = icon
                        break
                if inferred_icon:
                    break
        defaults.pop(CONF_ICON, None)
        if inferred_icon:
            defaults[CONF_ICON] = inferred_icon
        elif metadata_states:
            defaults[CONF_ICON] = _air_quality_default_icon(
                platform, *(state.name for state in metadata_states),
            )
        if air_quality_icon:
            defaults[CONF_ICON] = air_quality_icon
        defaults[CONF_ICON_TEMPLATE] = _source_metadata_template(
            entity_ids, CONF_ICON, "", require_unit=True,
        ) if not air_quality_icon else _literal_template("")
    source_device_classes = {
        str(state.attributes.get("device_class", "")).lower() for state in states
    }
    source_units = {
        unit for state in states if (unit := _source_metadata_unit(state))
    }
    if (
        platform == "sensor"
        and source_device_classes
        and "" not in source_device_classes
    ):
        if len(source_device_classes) == 1:
            domain_options = {CONF_CLASS: next(iter(source_device_classes))}
        else:
            domain_options = {}

        if len(source_units) == 1 and "" not in source_units:
            domain_options[CONF_UNIT_OF_MEASUREMENT] = next(iter(source_units))
        if not is_compatible_device_class_unit(
            domain_options.get(CONF_CLASS),
            domain_options.get(CONF_UNIT_OF_MEASUREMENT),
        ):
            # A gas device class measures volume, not gas concentration.  Do
            # not reproduce malformed source metadata on a new virtual sensor.
            domain_options.pop(CONF_CLASS, None)
        defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(domain_options)
    elif platform == "climate" and (len(states) == 1 or boiler_profile is not None):
        climate_index = boiler_profile[0] if boiler_profile is not None else 0
        climate_attributes = {
            name: _json_safe(value)
            for name, value in dict(states[climate_index].attributes).items()
            if name != ATTR_FRIENDLY_NAME
            and name != CONF_ICON
            and name not in TRANSIENT_SOURCE_ATTRIBUTE_NAMES
            and name not in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
        }
        domain_options, consumed_attributes = extract_climate_options(
            climate_attributes
        )
        if boiler_profile is not None:
            domain_options["hvac_modes"] = ["off", "heat"]
        defaults.update(
            {
                key: value
                for key, value in domain_options.items()
                if key in CLIMATE_FORM_FIELDS
            }
        )
        advanced_domain_options = {
            key: value
            for key, value in domain_options.items()
            if key not in CLIMATE_FORM_FIELDS
        }
        if advanced_domain_options:
            defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(
                advanced_domain_options,
            )
        if len(states) == 1:
            attributes = {
                key: value
                for key, value in attributes.items()
                if key not in consumed_attributes
            }
    elif platform == "fan" and (len(states) == 1 or fan_number_profile is not None):
        fan_state = (
            states[fan_number_profile[0]]
            if fan_number_profile is not None
            else states[0]
        )
        fan_attributes = {
            name: _json_safe(value)
            for name, value in dict(fan_state.attributes).items()
            if name != ATTR_FRIENDLY_NAME
            and name != CONF_ICON
            and name not in TRANSIENT_SOURCE_ATTRIBUTE_NAMES
            and name not in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
        }
        domain_options, consumed_attributes = extract_fan_options(fan_attributes)
        defaults.update(domain_options)
        attributes = {
            key: value
            for key, value in attributes.items()
            if key not in consumed_attributes
        }
    elif platform == "humidifier" and len(states) == 1:
        domain_options, consumed_attributes = extract_humidifier_options(attributes)
        defaults.update(domain_options)
        attributes = {
            key: value
            for key, value in attributes.items()
            if key not in consumed_attributes
        }

    if attributes:
        defaults[CONF_ATTRIBUTES_JSON] = _json_default(attributes)

    variable_names: list[str] = []
    template_sources: dict[str, str] = {}
    existing_variables: set[str] = set()
    for entity_id in entity_ids:
        variable_name = _source_variable_name(entity_id, existing_variables)
        variable_names.append(variable_name)
        template_sources[variable_name] = entity_id

    defaults[CONF_TEMPLATE_SOURCES_JSON] = _json_default(template_sources)
    if platform == "camera" and len(entity_ids) == 1 and source_domains[0] in {"camera", "image"}:
        defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(
            {
                CAMERA_SOURCE_ENTITY_OPTION: entity_ids[0],
            }
        )
    attribute_templates: dict[str, str] = {}
    source_command_actions = (
        _humidifier_component_command_actions(
            entity_ids,
            humidifier_component_profile,
        )
        if platform == "humidifier" and humidifier_component_profile is not None
        else _source_command_actions(platform, entity_ids, states)
    )
    if fan_number_profile is not None:
        fan_index, number_index = fan_number_profile
        speed_kind = _fan_number_speed_kind(
            entity_ids[number_index],
            states[number_index],
        )
        source_command_actions = _xiaomi_fan_command_actions(
            entity_ids[fan_index],
            entity_ids[number_index],
            speed_kind,
            source_command_actions,
        )
    if source_command_actions:
        defaults[CONF_COMMAND_ACTIONS_JSON] = _json_default(
            source_command_actions,
        )
    if boiler_profile is not None:
        defaults[bc.CALIBRATION_ENABLED] = boiler_calibration_enabled
        defaults[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE] = (
            boiler_calibration_template
        )
        climate_index, hot_water_switch_id = boiler_profile
        defaults[CONF_VALUE_TEMPLATE] = _boiler_mode_template(entity_ids[climate_index])
        defaults[CONF_COMMAND_ACTIONS_JSON] = _json_default(
            _boiler_command_actions(
                entity_ids[climate_index],
                states[climate_index],
                hot_water_switch_id,
                boiler_calibration_template if boiler_calibration_enabled else None,
            )
        )
    elif boiler_air_conditioner_profile is not None:
        defaults[bc.CALIBRATION_ENABLED] = boiler_calibration_enabled
        defaults[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE] = (
            boiler_calibration_template
        )
        boiler_index, air_conditioner_index, hot_water_switch_id = (
            boiler_air_conditioner_profile
        )
        source_command_actions.update(
            _boiler_air_conditioner_command_actions(
                entity_ids[boiler_index],
                entity_ids[air_conditioner_index],
                hot_water_switch_id,
                states[boiler_index],
                states[air_conditioner_index],
                (
                    boiler_calibration_template
                    if boiler_calibration_enabled
                    else None
                ),
            )
        )
        # State and native HVAC mode must be the same safe composite value.
        # Without this, a legacy generic value helper can pass ``unknown`` to
        # VirtualClimate while a source is reconnecting, even though native
        # templates correctly retain a valid HVAC mode.
        defaults[CONF_VALUE_TEMPLATE] = _boiler_air_conditioner_mode_template(
            entity_ids[boiler_index], entity_ids[air_conditioner_index]
        )
        defaults[CONF_COMMAND_ACTIONS_JSON] = _json_default(source_command_actions)
    elif platform == "binary_sensor" and presence_or_motion_class:
        defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(
            {
                CONF_CLASS: presence_or_motion_class,
            }
        )
        defaults[CONF_VALUE_TEMPLATE] = _presence_motion_helper_template(
            entity_ids,
            variable_names,
            presence_or_motion_class,
        )
    elif platform == "binary_sensor" and safety_boolean_sources:
        defaults[CONF_VALUE_TEMPLATE] = _binary_detection_helper_template(
            variable_names, "any_active"
        )
    elif (
        all_location or mixed_location_presence or all_presence_distance
    ) and platform == "device_tracker":
        # Device tracker coordinates need stateful priority retention after an
        # outlying device reaches its destination. The platform helper performs
        # that calculation and keeps this policy visible/editable in the UI.
        defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(
            {
                CONF_LOCATION_HELPER: {
                    "distance_threshold_meters": LOCATION_HELPER_DISTANCE_METERS,
                    "priority_window_seconds": LOCATION_HELPER_PRIORITY_WINDOW_SECONDS,
                },
            }
        )
        if mixed_location_presence:
            defaults[CONF_PRESENCE_CLASSIFICATION] = True
        defaults[CONF_VALUE_TEMPLATE] = ""
    elif fan_number_profile is not None:
        defaults[CONF_VALUE_TEMPLATE] = (
            f"{{{{ {variable_names[fan_number_profile[0]]} }}}}"
        )
    elif platform == "humidifier" and humidifier_component_profile is not None:
        defaults[CONF_VALUE_TEMPLATE] = (
            f"{{{{ {variable_names[humidifier_component_profile['switch']]} }}}}"
        )
    elif platform == "camera" and source_domains == ["image"]:
        defaults[CONF_VALUE_TEMPLATE] = "{{ 'on' }}"
    elif len(entity_ids) == 1:
        defaults[CONF_VALUE_TEMPLATE] = f"{{{{ {variable_names[0]} }}}}"
    elif all_boolean and platform in BOOLEAN_SOURCE_DOMAINS | {"binary_sensor"}:
        boolean_checks = [
            f"(({variable_name} | lower) in ['1', 'on', 'open', 'true', 'unlocked', 'yes'])"
            for variable_name in variable_names
        ]
        defaults[CONF_VALUE_TEMPLATE] = "{{ " + " and ".join(boolean_checks) + " }}"
    elif all_number:
        defaults[CONF_VALUE_TEMPLATE] = _robust_average_helper_template(
            variable_names,
            "'unknown'",
            _legacy_helpers=_legacy_helpers,
        )
        defaults[CONF_AVAILABILITY_TEMPLATE] = (
            "{{ (["
            + ", ".join(
                f"states({entity_id!r}) | is_number" for entity_id in entity_ids
            )
            + "] | select | list | count) > 0 }}"
        )
    elif all_datetime:
        defaults[CONF_VALUE_TEMPLATE] = _latest_datetime_helper_template(variable_names)
    elif all_date or all_time:
        defaults[CONF_VALUE_TEMPLATE] = (
            "{{ ["
            + ", ".join(variable_names)
            + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list | sort | last | default('unknown') }}"
        )
    elif (
        all_enum
        or len(set(source_domains)) == 1
        and (source_domains[0] in FIRST_KNOWN_STATE_SOURCE_DOMAINS)
    ):
        defaults[CONF_VALUE_TEMPLATE] = (
            "{% set values = ["
            + ", ".join(variable_names)
            + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list %}"
            "{{ values[0] if values else 'unknown' }}"
        )
    else:
        defaults[CONF_VALUE_TEMPLATE] = (
            "{% set values = ["
            + ", ".join(variable_names)
            + "] | reject('in', ['unknown', 'unavailable', 'none', '', none]) | list %}"
            "{{ values | join('') }}"
        )
        attribute_templates.update(
            {
                variable_name: f"{{{{ {variable_name} }}}}"
                for variable_name in variable_names
            }
        )

    attribute_source_ids = entity_ids
    attribute_source_states = states
    if fan_number_profile is not None:
        fan_index, _number_index = fan_number_profile
        attribute_source_ids = [entity_ids[fan_index]]
        attribute_source_states = [states[fan_index]]
    generated_attribute_templates = _attribute_reference_templates(
        platform,
        attribute_source_ids,
        attribute_source_states,
        _legacy_helpers=_legacy_helpers,
    )
    if platform == "humidifier" and humidifier_component_profile is not None:
        for attribute_name in {
            "device_class",
            "humidity",
            "max",
            "min",
            "mode",
            "options",
            "step",
            "unit_of_measurement",
        }:
            generated_attribute_templates.pop(attribute_name, None)
    for attribute_name, template in generated_attribute_templates.items():
        attribute_templates.setdefault(attribute_name, template)
    if attribute_templates:
        defaults[CONF_ATTRIBUTE_TEMPLATES_JSON] = _json_default(attribute_templates)

    # Keep every source-backed advanced editor useful on first open. These
    # helpers are deliberately conservative: the event hook is disabled until
    # the user enables it, while attribute helpers are immediately renderable.
    if entity_ids:
        primary_source = entity_ids[0]
        defaults.setdefault(
            CONF_ATTRIBUTE_SOURCES_JSON,
            _json_default({"source_state": f"{primary_source}.state"}),
        )
        defaults.setdefault(
            CONF_ATTRIBUTE_TEMPLATES_JSON,
            _json_default(
                {
                    "source_available": (
                        "{{ states("
                        + repr(primary_source)
                        + ") not in ['unknown', 'unavailable'] }}"
                    )
                }
            ),
        )
        defaults.setdefault(
            CONF_EVENT_HOOKS_JSON,
            _json_default(
                [
                    {
                        "enabled": False,
                        "trigger": "state",
                        ATTR_ENTITY_ID: [primary_source],
                        CONF_ATTRIBUTE_TEMPLATES: {
                            "last_triggered_state": "{{ trigger.to_state.state }}"
                        },
                    }
                ]
            ),
        )

    if boiler_profile is not None:
        climate_index, _hot_water_switch_id = boiler_profile
        native_templates = _native_reference_templates(
            platform,
            [entity_ids[climate_index]],
            [states[climate_index]],
            _legacy_helpers=_legacy_helpers,
        )
        native_templates.update(
            {
                "hvac_modes": "{{ ['off', 'heat'] }}",
                "hvac_mode": _boiler_mode_template(entity_ids[climate_index]),
            }
        )
        if boiler_calibration_enabled:
            native_templates.update(
                {
                    # Invert the outgoing curve for source updates and reloads.
                    "target_temperature": _boiler_target_temperature_template(
                        entity_ids[climate_index], boiler_calibration_template
                    ),
                    # The calibrated UI exposes room temperatures.
                    "min_temp": _literal_template(22),
                    "max_temp": _literal_template(40),
                    "target_temperature_step": _literal_template(1),
                }
            )
    elif boiler_air_conditioner_profile is not None:
        boiler_index, air_conditioner_index, _hot_water_switch_id = (
            boiler_air_conditioner_profile
        )
        native_templates = {
            property_name: _boiler_air_conditioner_native_template(
                property_name,
                entity_ids[boiler_index],
                states[boiler_index],
                entity_ids[air_conditioner_index],
                states[air_conditioner_index],
            )
            for property_name in CLIMATE_NATIVE_TEMPLATE_PROPERTIES
            if property_name not in {"hvac_modes", "hvac_mode"}
        }
        native_templates.update(
            {
                "hvac_modes": _boiler_air_conditioner_hvac_modes_template(
                    entity_ids[boiler_index],
                    entity_ids[air_conditioner_index],
                    states[air_conditioner_index],
                ),
                "hvac_mode": _boiler_air_conditioner_mode_template(
                    entity_ids[boiler_index], entity_ids[air_conditioner_index]
                ),
            }
        )
    elif fan_number_profile is not None:
        fan_index, number_index = fan_number_profile
        speed_kind = _fan_number_speed_kind(
            entity_ids[number_index],
            states[number_index],
        )
        native_templates = _native_reference_templates(
            platform,
            [entity_ids[fan_index]],
            [states[fan_index]],
            _legacy_helpers=_legacy_helpers,
        )
        native_templates["percentage"] = _xiaomi_fan_percentage_template(
            entity_ids[fan_index],
            entity_ids[number_index],
            speed_kind,
        )
        native_templates["speed_count"] = _xiaomi_fan_speed_count_template(
            entity_ids[number_index],
            speed_kind,
        )
    elif platform == "humidifier" and humidifier_component_profile is not None:
        native_templates = _humidifier_component_native_templates(
            entity_ids,
            states,
            humidifier_component_profile,
        )
    else:
        native_templates = (
            {}
            if all_location and platform == "device_tracker"
            else _native_reference_templates(
                platform, entity_ids, states, _legacy_helpers=_legacy_helpers,
            )
        )
    if (
        platform == "climate" and not _legacy_helpers
        and boiler_profile is None and boiler_air_conditioner_profile is None
        and all(entity_id.startswith("climate.") for entity_id in entity_ids)
    ):
        # Climate state attributes are already converted by HA to its display
        # unit, including limits and step sizes. Keep the entire helper profile
        # in that unit instead of interpreting Fahrenheit readings as Celsius.
        native_templates["temperature_unit"] = _literal_template(
            hass.config.units.temperature_unit,
        )
    source_color_modes = (
        states[0].attributes.get("supported_color_modes")
        if platform == "light" and len(entity_ids) == 1 else None
    )
    if (
        not _legacy_helpers
        and isinstance(source_color_modes, (list, tuple, set, frozenset))
        and any(mode in source_color_modes for mode in ("rgb", "rgbw", "rgbww"))
    ):
        # Matter extended colour uses HS/XY. The source may expose only RGB
        # channels; the runtime translates its colour values into this profile.
        source_modes = native_templates.get("supported_color_modes")
        if source_modes:
            native_templates["supported_color_modes"] = (
                "{% set source_modes = " + source_modes[2:-2].strip() + " %}"
                "{% set ns = namespace(modes=[]) %}"
                "{% for mode in source_modes %}"
                "{% set mapped = 'hs' if mode in ['rgb', 'rgbw', 'rgbww'] else mode %}"
                "{% if mapped not in ns.modes %}"
                "{% set ns.modes = ns.modes + [mapped] %}"
                "{% endif %}{% endfor %}{{ ns.modes }}"
            )
        source = repr(entity_ids[0])
        hs_fallback = native_templates["hs_color"][2:-2].strip()
        # Carry the channel format to the native light boundary, where HA's
        # colour utilities can convert RGBW/RGBWW without losing white light.
        native_templates["hs_color"] = (
            "{% set mode = state_attr(" + source + ", 'color_mode') %}"
            "{% set channels = state_attr(" + source + ", (mode | string) ~ '_color') %}"
            "{{ {'mode': mode, 'color': channels} if mode in ['rgb', 'rgbw', 'rgbww'] "
            "and channels is not none else " + hs_fallback + " }}"
        )
    if platform == "camera" and len(entity_ids) == 1:
        if url := frigate_camera_stream_url(hass, entity_ids[0]):
            native_templates["stream_source"] = _literal_template(url)
    if platform in DOMAIN_NATIVE_TEMPLATE_PROPERTIES and not (
        all_location and platform == "device_tracker"
    ):
        defaults[CONF_NATIVE_VALUE_TEMPLATES] = _native_template_defaults(
            platform,
            {CONF_NATIVE_VALUE_TEMPLATES: native_templates},
        )
    if (
        platform == "fan"
        and len(entity_ids) == 1
        and entity_ids[0].startswith("fan.")
        and _is_onoff_only_fan(states[0])
    ):
        defaults = _apply_matter_fan_onoff_helper(defaults, entity_ids[0])
    if platform == "light" and len(states) > 1:
        # The selected Matter type remains an explicit config-flow control,
        # but the generated helper never advertises a mode beyond the least
        # capable selected source.  This makes RGB + colour-temperature a
        # colour-temperature virtual bulb, and any on/off source an on/off
        # virtual bulb.
        capability = _lowest_light_capability(states)
        defaults[CONF_NATIVE_VALUE_TEMPLATES]["supported_color_modes"] = (
            _literal_template(_LIGHT_CAPABILITY_MODES[capability])
        )

    if not mirror_source and platform == "sensor" and states and all(
        aq_options.infer_quantity(state) in aq_options.VOC_QUANTITIES for state in states
    ):
        profile = _sensor_unit_conversion_transforms(
            [state.attributes.get(CONF_UNIT_OF_MEASUREMENT) for state in states],
            aq_options.VOC_QUANTITIES[0],
        )
        if profile is not None:
            unit, transforms = profile
            source_name = defaults.get(CONF_ENTITY_NAME)
            defaults = _apply_sensor_conversion_defaults(
                hass, defaults,
                (tuple(entity_ids), "state", aq_options.VOC_QUANTITIES[0], None, unit, "direct", transforms),
            )
            if source_name is not None:
                defaults[CONF_ENTITY_NAME] = source_name
    if mirror_source:
        defaults[CONF_SOURCE_DEVICE_COPY] = True
        # An unpressed button/event has no timestamp yet. Other domains keep
        # the existing unknown-source guard, avoiding fabricated off/zero data.
        unavailable_states = ["unavailable"] if platform in {"button", "event"} else ["unknown", "unavailable"]
        defaults[CONF_AVAILABILITY_TEMPLATE] = (
            f"{{{{ states[{entity_ids[0]!r}] is not none "
            f"and states({entity_ids[0]!r}) not in {unavailable_states!r} }}}}"
        )
    return defaults


def _reference_edit_defaults(
    current_defaults: dict[str, Any],
    reference_defaults: dict[str, Any],
    auto_helper: Mapping | bool | None = None,
    *,
    force_template_helper: bool = False,
    source_entities_text: str | None = None,
) -> dict[str, Any]:
    if not reference_defaults and source_entities_text is None:
        return current_defaults

    merged = dict(current_defaults)
    if reference_defaults:
        if reference_defaults.get(CONF_SOURCE_DEVICE_COPY):
            merged[CONF_SOURCE_DEVICE_COPY] = True
        else:
            merged.pop(CONF_SOURCE_DEVICE_COPY, None)
    # The source selector is authoritative even when the helper/template was
    # customized. Otherwise changing the selector silently keeps subscriptions
    # to entities that the user explicitly removed.
    merged[CONF_SOURCE_ENTITIES_TEXT] = (
        source_entities_text
        if source_entities_text is not None
        else reference_defaults.get(CONF_SOURCE_ENTITIES_TEXT, "")
    )
    if isinstance(auto_helper, Mapping):
        auto_profile = _auto_helper_profile(dict(auto_helper))
    elif auto_helper is True:
        auto_profile = _auto_helper_profile(current_defaults)
    else:
        auto_profile = None
    if auto_profile is None and not force_template_helper:
        return merged

    templates_are_generated = force_template_helper or (
        auto_profile is not None
        and _auto_helper_templates_match(current_defaults, auto_profile)
    )
    for field in _AUTO_HELPER_PROFILE_FIELDS:
        if field == CONF_SOURCE_ENTITIES_TEXT:
            continue
        if field == CONF_NATIVE_VALUE_TEMPLATES:
            merged[field] = _merge_native_helper_templates(
                current_defaults,
                reference_defaults,
                auto_profile,
                force_template_helper=force_template_helper,
            )
            continue
        if field == CONF_ATTRIBUTE_TEMPLATES_JSON:
            merged[field] = _merge_attribute_helper_templates(
                current_defaults,
                reference_defaults,
                auto_profile,
                force_template_helper=force_template_helper,
            )
            continue
        if field == CONF_COMMAND_ACTIONS_JSON:
            merged[field] = _merge_command_helper_actions(
                current_defaults,
                reference_defaults,
                auto_profile,
                force_template_helper=force_template_helper,
            )
            continue
        if field in _AUTO_HELPER_TEMPLATE_FIELDS:
            if templates_are_generated:
                merged[field] = reference_defaults.get(field, "")
            continue
        if field in _AUTO_HELPER_INDEPENDENT_TEMPLATE_FIELDS:
            current_value = _canonical_auto_helper_value(
                field,
                current_defaults.get(field, ""),
            )
            baseline_value = (
                auto_profile.get(field, "") if auto_profile is not None else ""
            )
            if force_template_helper or current_value == baseline_value:
                merged[field] = reference_defaults.get(field, "")
            continue
        if reference_defaults and (
            force_template_helper
            or (
                auto_profile is not None
                and _canonical_auto_helper_value(
                    field,
                    current_defaults.get(
                        field,
                        [] if field in CLIMATE_MODE_LIST_FIELDS else "",
                    ),
                )
                == auto_profile.get(
                    field,
                    [] if field in CLIMATE_MODE_LIST_FIELDS else "",
                )
            )
        ):
            if field in reference_defaults:
                merged[field] = reference_defaults[field]
            else:
                merged.pop(field, None)

    old_entity_id = _text_default(current_defaults.get(ATTR_ENTITY_ID)).strip()
    new_platform = merged.get(CONF_PLATFORM)
    if old_entity_id and new_platform in VIRTUAL_ENTITY_DOMAINS:
        _, separator, object_id = old_entity_id.partition(".")
        if separator and object_id:
            merged[ATTR_ENTITY_ID] = f"{new_platform}.{object_id}"
    return merged


def _refresh_add_reference_defaults(
    hass,
    user_input: dict[str, Any],
    reference_defaults: dict[str, Any],
    *,
    use_template_helper: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Refresh untouched generated fields after sources change on an add form."""
    submitted_sources = _parse_source_entities(
        user_input.get(CONF_SOURCE_ENTITIES_TEXT, ""),
    )
    reference_sources = _stored_entity_ids(
        reference_defaults.get(CONF_SOURCE_ENTITIES_TEXT),
    )
    submitted_platform = user_input.get(CONF_PLATFORM)
    reference_platform = reference_defaults.get(CONF_PLATFORM)
    if submitted_sources == reference_sources and (
        len(submitted_sources) != 1 or submitted_platform == reference_platform
    ):
        return user_input, reference_defaults

    _validate_mergeable_source_entities(
        submitted_sources,
        CONF_SOURCE_ENTITIES_TEXT,
    )
    boiler_options = {
        "boiler_temperature_calibration_enabled": user_input.get(
            bc.CALIBRATION_ENABLED, reference_defaults.get(bc.CALIBRATION_ENABLED, False)
        ),
        "boiler_temperature_calibration_template": user_input.get(
            CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
            reference_defaults.get(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE),
        ),
    }
    try:
        if len(submitted_sources) == 1 and submitted_platform in VIRTUAL_ENTITY_DOMAINS:
            refreshed_reference_defaults = _reference_entity_defaults(
                hass,
                submitted_sources,
                submitted_platform,
                (submitted_platform,),
                mirror_source=reference_defaults.get(CONF_SOURCE_DEVICE_COPY) is True,
                **boiler_options,
            )
        else:
            refreshed_reference_defaults = _reference_entity_defaults(
                hass,
                submitted_sources,
                **boiler_options,
            )
    except InvalidEntityReference:
        # A syntactically valid future/unloaded source can still be saved, but
        # cannot provide state or attributes for helper generation yet.
        refreshed_reference_defaults = {}

    if use_template_helper:
        refreshed_input = _reference_edit_defaults(
            user_input,
            refreshed_reference_defaults,
            _auto_helper_profile(reference_defaults),
            source_entities_text="\n".join(submitted_sources),
        )
    else:
        refreshed_input = dict(user_input)
        refreshed_input[CONF_SOURCE_ENTITIES_TEXT] = "\n".join(submitted_sources)
    return refreshed_input, refreshed_reference_defaults


def _without_template_helpers(reference_defaults: Mapping) -> dict[str, Any]:
    """Keep copied source values while removing generated helper templates."""
    defaults = dict(reference_defaults)
    for field_name in (
        CONF_VALUE_TEMPLATE,
        CONF_AVAILABILITY_TEMPLATE,
        CONF_ICON_TEMPLATE,
        CONF_TEMPLATE_SOURCES_JSON,
        CONF_ATTRIBUTE_TEMPLATES_JSON,
        CONF_NATIVE_TEMPLATES_JSON,
        CONF_NATIVE_VALUE_TEMPLATES,
        CONF_COMMAND_ACTIONS_JSON,
    ):
        defaults.pop(field_name, None)

    domain_options_value = defaults.get(CONF_DOMAIN_OPTIONS_JSON)
    if domain_options_value:
        try:
            domain_options = _parse_domain_options(domain_options_value)
        except InvalidJson:
            domain_options = None
        if isinstance(domain_options, dict) and CONF_LOCATION_HELPER in domain_options:
            domain_options.pop(CONF_LOCATION_HELPER, None)
            if domain_options:
                defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(domain_options)
            else:
                defaults.pop(CONF_DOMAIN_OPTIONS_JSON, None)
    return defaults


def _attribute_template_mapping(value: Any) -> dict[str, str]:
    """Normalize attribute helper JSON without trusting legacy stored data."""
    if isinstance(value, str):
        if not value.strip():
            return {}
        try:
            value = yaml.load(value, Loader=_StrictYamlLoader)
        except (TypeError, ValueError, yaml.YAMLError):
            return {}
    if not isinstance(value, Mapping):
        return {}
    return {
        str(attribute_name): repair_legacy_enum_template(template)
        for attribute_name, template in _plain_options(value).items()
        if isinstance(attribute_name, str)
        and attribute_name.strip()
        and isinstance(template, str)
        and template.strip()
    }


def _merge_attribute_helper_templates(
    current_defaults: Mapping,
    reference_defaults: Mapping,
    auto_profile: Mapping | None,
    *,
    force_template_helper: bool,
) -> str:
    """Refresh generated attribute helpers while preserving per-key edits."""
    current = _attribute_template_mapping(
        current_defaults.get(CONF_ATTRIBUTE_TEMPLATES_JSON),
    )
    generated = _attribute_template_mapping(
        reference_defaults.get(CONF_ATTRIBUTE_TEMPLATES_JSON),
    )
    baseline = _attribute_template_mapping(
        auto_profile.get(CONF_ATTRIBUTE_TEMPLATES_JSON) if auto_profile else None,
    )

    if force_template_helper:
        return _json_default(generated)

    merged = {}
    for attribute_name in current.keys() | generated.keys() | baseline.keys():
        current_value = current.get(attribute_name, "")
        if current_value == baseline.get(attribute_name, ""):
            next_value = generated.get(attribute_name, "")
        else:
            next_value = current_value
        if next_value:
            merged[attribute_name] = next_value
    return _json_default(merged)


def _native_template_mapping(value: Any) -> dict[str, str]:
    """Normalize editable native helper templates into a plain mapping."""
    if not isinstance(value, Mapping):
        return {}
    return {
        str(property_name): repair_legacy_enum_template(template)
        for property_name, template in _plain_options(value).items()
        if isinstance(template, str)
    }


def _configured_sensor_unit_fallback(defaults: Mapping) -> str | None:
    """Return a known persisted sensor unit suitable for a source fallback.

    A source can be unavailable while an edit's automatic helper is rebuilt.
    In that case the generated metadata helper deliberately renders ``none``.
    Persisting that as the new helper loses the only durable unit after a
    reload, even though the existing entity had an explicit unit.  Accept only
    static Jinja literals here; dynamic user templates must remain untouched.
    """
    try:
        options = _parse_domain_options(defaults.get(CONF_DOMAIN_OPTIONS_JSON))
    except (AttributeError, InvalidJson):
        options = {}
    candidates = [options.get(CONF_UNIT_OF_MEASUREMENT)]
    template = _native_template_mapping(
        defaults.get(CONF_NATIVE_VALUE_TEMPLATES)
    ).get("native_unit_of_measurement")
    if isinstance(template, str):
        match = re.fullmatch(r"\s*\{\{\s*(.*?)\s*\}\}\s*", template, re.DOTALL)
        if match:
            try:
                candidates.append(ast.literal_eval(match.group(1)))
            except (SyntaxError, ValueError):
                pass
    for candidate in candidates:
        unit = aq_options.normalize_unit(candidate)
        if unit and unit.lower() not in {"none", "null", "unknown", "unavailable"}:
            return unit
    return None


def _with_sensor_unit_fallback(template: str, fallback: str | None) -> str:
    """Keep a prior explicit unit when a regenerated source helper lacks one."""
    if fallback and template.rstrip().endswith("else none }}"):
        return template.rstrip()[: -len("else none }}")] + "else " + repr(fallback) + " }}"
    return template


def _merge_native_helper_templates(
    current_defaults: Mapping,
    reference_defaults: Mapping,
    auto_profile: Mapping | None,
    *,
    force_template_helper: bool,
) -> dict[str, str]:
    """Refresh generated native templates while preserving per-field edits."""
    platform = reference_defaults.get(
        CONF_PLATFORM,
        current_defaults.get(CONF_PLATFORM),
    )
    properties = DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ())
    current = _native_template_mapping(
        current_defaults.get(CONF_NATIVE_VALUE_TEMPLATES),
    )
    generated = _native_template_mapping(
        reference_defaults.get(CONF_NATIVE_VALUE_TEMPLATES),
    )
    baseline = _native_template_mapping(
        auto_profile.get(CONF_NATIVE_VALUE_TEMPLATES) if auto_profile else None,
    )

    merged = {}
    sensor_unit_fallback = (
        _configured_sensor_unit_fallback(current_defaults)
        if platform == "sensor"
        else None
    )
    for property_name in properties:
        current_value = current.get(property_name, "")
        if force_template_helper or current_value == baseline.get(property_name, ""):
            next_value = generated.get(property_name, "")
        else:
            next_value = current_value
        if property_name == "native_unit_of_measurement" and next_value:
            next_value = _with_sensor_unit_fallback(next_value, sensor_unit_fallback)
        if next_value:
            merged[property_name] = next_value
    return merged


def _command_action_mapping(value: Any) -> dict[str, Any]:
    """Normalize editable command actions for per-command helper merging."""
    if isinstance(value, str):
        if not value.strip():
            return {}
        try:
            value = _parse_json_value(value, CONF_COMMAND_ACTIONS_JSON)
        except InvalidJson:
            return {}
    if not isinstance(value, Mapping):
        return {}
    return {
        str(command).strip(): repair_legacy_template_data(spec)
        for command, spec in _plain_options(value).items()
        if isinstance(command, str) and command.strip()
    }


def _merge_command_helper_actions(
    current_defaults: Mapping,
    reference_defaults: Mapping,
    auto_profile: Mapping | None,
    *,
    force_template_helper: bool,
) -> str:
    """Refresh generated commands while preserving independently edited ones."""
    current = _command_action_mapping(
        current_defaults.get(CONF_COMMAND_ACTIONS_JSON),
    )
    generated = _command_action_mapping(
        reference_defaults.get(CONF_COMMAND_ACTIONS_JSON),
    )
    baseline = _command_action_mapping(
        auto_profile.get(CONF_COMMAND_ACTIONS_JSON) if auto_profile else None,
    )
    if force_template_helper:
        return _json_default(generated)

    merged = {}
    missing = object()
    for command in sorted(current.keys() | generated.keys() | baseline.keys()):
        current_spec = current.get(command, missing)
        baseline_spec = baseline.get(command, missing)
        if current_spec == baseline_spec:
            next_spec = generated.get(command, missing)
        else:
            next_spec = current_spec
        if next_spec is not missing:
            merged[command] = next_spec
    return _json_default(merged)


def _auto_helper_field_default(field: str) -> Any:
    """Return the canonical empty value for an auto-helper field."""
    if field in CLIMATE_MODE_LIST_FIELDS:
        return []
    if field == CONF_NATIVE_VALUE_TEMPLATES:
        return {}
    return ""


def _canonical_auto_helper_value(field: str, value: Any) -> Any:
    """Normalize helper values that round-trip through entity storage."""
    value = _plain_options(value)
    if field == CONF_SOURCE_ENTITIES_TEXT:
        try:
            return "\n".join(_parse_source_entities(value))
        except (AttributeError, InvalidEntityReference):
            return value

    if field == CONF_TEMPLATE_SOURCES_JSON:
        try:
            return _json_default(_parse_template_sources(value))
        except (AttributeError, InvalidJson):
            return value

    if field == CONF_NATIVE_VALUE_TEMPLATES:
        return _native_template_mapping(value)

    if field in _AUTO_HELPER_JSON_FIELDS:
        try:
            parsed = _parse_json_value(value, field)
        except (AttributeError, InvalidJson):
            return value
        return _json_default(parsed)

    return value


def _auto_helper_profile(defaults: dict[str, Any]) -> dict[str, Any]:
    """Create a stable record of the generated helper fields."""
    profile = {
        field: _canonical_auto_helper_value(
            field,
            defaults.get(field, _auto_helper_field_default(field)),
        )
        for field in _AUTO_HELPER_PROFILE_FIELDS
    }
    if defaults.get(CONF_SOURCE_DEVICE_COPY) is True:
        profile[CONF_SOURCE_DEVICE_COPY] = True
    return profile


def _auto_helper_templates_match(
    defaults: dict[str, Any],
    profile: Mapping,
) -> bool:
    """Return whether the editable templates still match a helper baseline."""
    normalized_profile = _auto_helper_profile(dict(profile))
    return all(
        _canonical_auto_helper_value(
            field,
            defaults.get(field, _auto_helper_field_default(field)),
        )
        == normalized_profile.get(field, _auto_helper_field_default(field))
        for field in _AUTO_HELPER_TEMPLATE_FIELDS
    )


def _template_source_entity_ids(entity: Mapping) -> list[str]:
    """Extract source IDs in their stored template-variable order."""
    template_sources = entity.get(CONF_TEMPLATE_SOURCES)
    if not isinstance(template_sources, Mapping):
        return []

    entity_ids = []
    for source in template_sources.values():
        if isinstance(source, str):
            entity_id = source
        elif isinstance(source, Mapping):
            entity_id = source.get(ATTR_ENTITY_ID)
        else:
            continue
        if not isinstance(entity_id, str):
            continue
        try:
            entity_ids.append(cv.entity_id(entity_id.strip()))
        except vol.Invalid:
            continue
    return list(dict.fromkeys(entity_ids))


def _template_source_entity_ids_by_usage(
    entity: Mapping,
    defaults: Mapping,
) -> list[str]:
    """Recover source order from variable usage when JSON keys were sorted."""
    template_sources = entity.get(CONF_TEMPLATE_SOURCES)
    value_template = defaults.get(CONF_VALUE_TEMPLATE)
    if not isinstance(template_sources, Mapping) or not isinstance(value_template, str):
        return []

    ranked_sources = []
    for index, (variable_name, source) in enumerate(template_sources.items()):
        if not isinstance(variable_name, str):
            continue
        if isinstance(source, str):
            entity_id = source
        elif isinstance(source, Mapping):
            entity_id = source.get(ATTR_ENTITY_ID)
        else:
            continue
        if not isinstance(entity_id, str):
            continue
        try:
            entity_id = cv.entity_id(entity_id.strip())
        except vol.Invalid:
            continue
        match = re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(variable_name)}(?![A-Za-z0-9_])",
            value_template,
        )
        if match is None:
            return []
        ranked_sources.append((match.start(), index, entity_id))

    if not ranked_sources:
        return []
    ranked_sources.sort()
    return list(dict.fromkeys(item[2] for item in ranked_sources))


def _legacy_auto_helper_profiles(
    reference_defaults: dict[str, Any],
    source_entities: list[str],
) -> list[dict[str, Any]]:
    """Return exact helper formats generated by older Virtual Layer releases."""
    if len(source_entities) < 2:
        return []

    existing_variables: set[str] = set()
    variable_names = [
        _source_variable_name(entity_id, existing_variables)
        for entity_id in source_entities
    ]
    legacy_defaults = dict(reference_defaults)
    platform = reference_defaults.get(CONF_PLATFORM)
    if platform == "binary_sensor":
        boolean_checks = [
            f"(({variable_name} | lower) in ['1', 'on', 'open', 'true', 'unlocked', 'yes'])"
            for variable_name in variable_names
        ]
        legacy_defaults[CONF_VALUE_TEMPLATE] = (
            "{{ " + " or ".join(boolean_checks) + " }}"
        )
    elif platform == "sensor" and "set threshold" in str(
        reference_defaults.get(CONF_VALUE_TEMPLATE, "")
    ):
        # Before the robust numeric helper was introduced, generated sensor
        # merges used this simple average. Recognize it exactly so an untouched
        # legacy helper is upgraded on the next automatic/forced source edit,
        # rather than being mistaken for a user customization.
        legacy_defaults[CONF_VALUE_TEMPLATE] = (
            "{% set values = ["
            + ", ".join(variable_names)
            + "] | select('is_number') | map('float') | list %}"
            "{{ (values | average) if values else 'unknown' }}"
        )
        legacy_defaults[CONF_AVAILABILITY_TEMPLATE] = (
            "{{ "
            + " and ".join(
                f"states({entity_id!r}) not in ['unknown', 'unavailable']"
                for entity_id in source_entities
            )
            + " }}"
        )
    else:
        return []
    return [_auto_helper_profile(legacy_defaults)]


def _existing_auto_helper_profile(
    hass, entity, defaults: dict[str, Any]
) -> dict[str, Any] | None:
    """Return the generated baseline used to detect per-field customization."""
    saved_profile = entity.get(CONF_AUTO_HELPER)
    if isinstance(saved_profile, Mapping):
        primary_profile = _auto_helper_profile(_plain_options(saved_profile))
    elif saved_profile is True:
        primary_profile = _auto_helper_profile(defaults)
    else:
        primary_profile = None

    # Recover entries left half-updated by older edit flows: source_entities
    # and auto_helper may already describe the new selection while the actual
    # templates still contain an untouched helper for the previous sources.
    candidate_source_lists = [
        _template_source_entity_ids_by_usage(entity, defaults),
        _template_source_entity_ids(entity),
        _stored_entity_ids(entity.get(CONF_SOURCE_ENTITIES)),
    ]
    checked_source_lists: set[tuple[str, ...]] = set()
    for source_entities in candidate_source_lists:
        source_key = tuple(source_entities)
        if not source_entities or source_key in checked_source_lists:
            continue
        checked_source_lists.add(source_key)
        try:
            reference_defaults = _reference_entity_defaults(
                hass, source_entities,
                mirror_source=bool((primary_profile or {}).get(CONF_SOURCE_DEVICE_COPY)),
                boiler_temperature_calibration_enabled=entity.get(bc.CALIBRATION_ENABLED, True),
                boiler_temperature_calibration_template=entity.get(
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                ),
            )
        except InvalidEntityReference:
            continue
        candidates = [
            _auto_helper_profile(reference_defaults),
            *_legacy_auto_helper_profiles(reference_defaults, source_entities),
        ]
        # Recreate the previous generator exactly, including missing-property
        # literals, so automatic edits upgrade untouched pre-fix helpers.
        legacy_reference = _reference_entity_defaults(
            hass, source_entities,
            mirror_source=bool((primary_profile or {}).get(CONF_SOURCE_DEVICE_COPY)),
            boiler_temperature_calibration_enabled=entity.get(bc.CALIBRATION_ENABLED, True),
            boiler_temperature_calibration_template=entity.get(
                CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
            ),
            _legacy_helpers=True,
        )
        if primary_profile is None and len(source_entities) > 1:
            # Before profiles were saved, absent native telemetry produced
            # literal defaults. It may have appeared since; recognize those
            # exact old defaults even when today's snapshot has the property.
            legacy_native = legacy_reference.get(CONF_NATIVE_VALUE_TEMPLATES, {})
            current_native = _native_template_mapping(
                defaults.get(CONF_NATIVE_VALUE_TEMPLATES),
            )
            platform = reference_defaults.get(CONF_PLATFORM)
            for name in legacy_native:
                literal = _literal_template(_native_source_helper_default(platform, name))
                if current_native.get(name) == literal:
                    legacy_native[name] = literal
        candidates.append(_auto_helper_profile(legacy_reference))
        if primary_profile is not None:
            candidates.insert(0, primary_profile)
        # Source/value signatures can stay identical across generator versions.
        # Prefer the baseline matching the most native/attribute fields, so an
        # old helper is refreshed per field instead of marked as customized.
        native = _native_template_mapping(defaults.get(CONF_NATIVE_VALUE_TEMPLATES))
        attributes = _canonical_auto_helper_value(
            CONF_ATTRIBUTE_TEMPLATES_JSON,
            defaults.get(CONF_ATTRIBUTE_TEMPLATES_JSON, ""),
        )
        candidates.sort(
            key=lambda candidate: sum(
                candidate.get(CONF_NATIVE_VALUE_TEMPLATES, {}).get(name) == template
                for name, template in native.items()
            ) + (
                candidate.get(CONF_ATTRIBUTE_TEMPLATES_JSON, "") == attributes
            ),
            reverse=True,
        )
        for candidate in candidates:
            if _auto_helper_templates_match(defaults, candidate):
                return candidate

    return primary_profile


def _set_auto_helper_profile(
    entity: dict[str, Any],
    _submitted_defaults: dict[str, Any],
    reference_defaults: dict[str, Any],
    current_profile: dict[str, Any] | None = None,
) -> None:
    """Persist the generated baseline for later per-field customization checks."""
    if not reference_defaults and current_profile is None:
        return
    expected_profile = (
        _auto_helper_profile(reference_defaults)
        if reference_defaults
        else current_profile
    )
    if expected_profile:
        entity[CONF_AUTO_HELPER] = expected_profile


def _entity_form_defaults(
    device_name: str,
    entity: dict[str, Any],
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entity = _plain_options(entity)
    for field_name in (
        CONF_ATTRIBUTES,
        CONF_ATTRIBUTE_SOURCES,
        CONF_ATTRIBUTE_TEMPLATES,
    ):
        field_value = entity.get(field_name)
        if isinstance(field_value, Mapping):
            cleaned = _without_transient_source_attributes(field_value)
            if field_name == CONF_ATTRIBUTE_TEMPLATES:
                cleaned = repair_legacy_template_data(cleaned)
            if cleaned:
                entity[field_name] = cleaned
            else:
                entity.pop(field_name, None)
    if entity.get(CONF_PLATFORM) == "climate":
        entity = migrate_legacy_climate_attributes(entity)
    elif entity.get(CONF_PLATFORM) == "fan":
        entity = migrate_legacy_fan_attributes(entity)
    elif entity.get(CONF_PLATFORM) == "humidifier":
        entity = migrate_legacy_humidifier_attributes(entity)
    device = _get_device_attributes(options or {}, device_name)
    platform = entity.get(CONF_PLATFORM, DEFAULT_ENTITY_DOMAIN)
    if platform not in VIRTUAL_ENTITY_DOMAINS:
        platform = DEFAULT_ENTITY_DOMAIN
    stored_native_templates = _native_template_mapping(
        entity.get(CONF_NATIVE_TEMPLATES)
    )
    managed_native_properties = set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ()))
    native_value_templates = {
        property_name: template_value
        for property_name, template_value in stored_native_templates.items()
        if property_name in managed_native_properties
        and isinstance(template_value, str)
        and template_value
    }
    additional_native_templates = {
        property_name: template_value
        for property_name, template_value in stored_native_templates.items()
        if property_name not in managed_native_properties
    }
    defaults = {
        CONF_DEVICE_NAME: _device_display_name(device_name, device),
        CONF_DEVICE_ID: _text_default(device.get(ATTR_DEVICE_ID), device_name),
        CONF_DEVICE_MANUFACTURER: _text_default(device.get(CONF_MANUFACTURER)),
        CONF_DEVICE_MODEL: _text_default(device.get(CONF_MODEL)),
        CONF_DEVICE_SW_VERSION: _text_default(device.get(CONF_SW_VERSION)),
        CONF_DEVICE_HW_VERSION: _text_default(device.get(CONF_HW_VERSION)),
        CONF_DEVICE_SERIAL_NUMBER: _text_default(device.get(CONF_SERIAL_NUMBER)),
        CONF_DEVICE_CONFIGURATION_URL: _text_default(
            device.get(CONF_CONFIGURATION_URL)
        ),
        CONF_DEVICE_SUGGESTED_AREA: _text_default(device.get(CONF_SUGGESTED_AREA)),
        CONF_DEVICE_VIA_DEVICE_ID: _text_default(device.get(CONF_VIA_DEVICE_ID)),
        CONF_ENTITY_NAME: _text_default(entity.get(CONF_NAME), "Virtual Entity"),
        CONF_ICON: _text_default(entity.get(CONF_ICON)),
        CONF_ICON_TEMPLATE: repair_legacy_enum_template(
            _text_default(entity.get(CONF_ICON_TEMPLATE))
        ),
        ATTR_ENTITY_ID: _text_default(_virtual_entity_id(entity)),
        CONF_PLATFORM: platform,
        CONF_INITIAL_VALUE: _text_default(
            entity.get(CONF_INITIAL_VALUE),
            DEFAULT_ENTITY_VALUE,
        ),
        CONF_INITIAL_AVAILABILITY: _boolean_default(
            entity.get(CONF_INITIAL_AVAILABILITY, True),
            True,
        ),
        CONF_PERSISTENT: _boolean_default(entity.get(CONF_PERSISTENT, True), True),
        CONF_SOURCE_ENTITIES_TEXT: _multiline_list_default(
            entity.get(CONF_SOURCE_ENTITIES),
        ),
        CONF_TEMPLATE_SOURCES_JSON: _json_default(entity.get(CONF_TEMPLATE_SOURCES)),
        CONF_PULL_INTERVAL: _nonnegative_int_default(entity.get(CONF_PULL_INTERVAL)),
        CONF_DIAGNOSTIC_INTERVAL: _nonnegative_int_default(
            entity.get(CONF_DIAGNOSTIC_INTERVAL, DEFAULT_DIAGNOSTIC_INTERVAL)
        ),
        CONF_DIAGNOSTIC_DETAILS: _boolean_default(entity.get(CONF_DIAGNOSTIC_DETAILS, True), True),
        CONF_ATTRIBUTE_CLEANUP_INTERVAL: _nonnegative_int_default(entity.get(CONF_ATTRIBUTE_CLEANUP_INTERVAL)),
        CONF_DIAGNOSTIC_ATTRIBUTES: _multiline_list_default(entity.get(CONF_DIAGNOSTIC_ATTRIBUTES, [])),
        CONF_VALUE_TEMPLATE: repair_legacy_enum_template(
            _text_default(entity.get(CONF_VALUE_TEMPLATE))
        ),
        CONF_AVAILABILITY_TEMPLATE: repair_legacy_enum_template(
            _text_default(entity.get(CONF_AVAILABILITY_TEMPLATE))
        ),
        CONF_EVENT_HOOKS_JSON: _json_default(
            repair_legacy_template_data(entity.get(CONF_EVENT_HOOKS))
        ),
        CONF_ATTRIBUTES_JSON: _json_default(entity.get(CONF_ATTRIBUTES)),
        CONF_ATTRIBUTE_SOURCES_JSON: _json_default(entity.get(CONF_ATTRIBUTE_SOURCES)),
        CONF_ATTRIBUTE_TEMPLATES_JSON: _json_default(
            entity.get(CONF_ATTRIBUTE_TEMPLATES)
        ),
        CONF_NATIVE_TEMPLATES_JSON: _json_default(additional_native_templates),
        CONF_NATIVE_VALUE_TEMPLATES: native_value_templates,
        CONF_MEDIA_PLAYER_SOURCE_PRIORITIES: _mapping_or_empty(
            entity.get(CONF_MEDIA_PLAYER_SOURCE_PRIORITIES)
        ),
        CONF_MEDIA_PLAYER_SOURCE_PRIORITY: _media_player_common_priority(entity),
        CONF_MATTERBRIDGE_CONTROL_LABEL: _text_default(
            entity.get(CONF_MATTERBRIDGE_CONTROL_LABEL), DEFAULT_CONTROL_LABEL
        ),
        CONF_MATTERBRIDGE_CONTROLS_ENABLED: _boolean_default(
            entity.get(CONF_MATTERBRIDGE_CONTROLS_ENABLED), False
        ),
        CONF_COMMAND_ACTIONS_JSON: _json_default(
            repair_legacy_template_data(entity.get(CONF_COMMAND_ACTIONS))
        ),
    }
    if platform == "climate":
        defaults[bc.CALIBRATION_ENABLED] = entity.get(bc.CALIBRATION_ENABLED, True)
        defaults[bc.ENABLED] = entity.get(bc.ENABLED, False)
        defaults.update({key: entity.get(key, value) for key, value in bc.FLOOR_DEFAULTS.items()})
        defaults.update({key: entity.get(key, value) for key, value in sc.DEFAULTS.items()})
        defaults[bc.FORMULA] = entity.get(bc.FORMULA, bc.DEFAULT_FORMULA)
        if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE in entity:
            defaults[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE] = (
                repair_legacy_enum_template(
                    _text_default(entity[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE])
                )
            )
        defaults[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID] = _stored_entity_ids(
            entity.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
        )
    polygon = entity.get(CONF_POLYGONAL_ZONE)
    if not isinstance(polygon, Mapping):
        polygon = {}
    defaults.update(
        {
            CONF_POLYGON_GEOJSON_JSON: _json_default(polygon.get(CONF_POLYGON_GEOJSON)),
            CONF_POLYGON_CATALOG_IDS: polygon.get(CATALOG_IDS, []),
            CONF_POLYGON_FILES_TEXT: _multiline_list_default(
                polygon.get(CONF_POLYGON_FILES),
            ),
            CONF_POLYGON_PERSON: _text_default(
                polygon.get(CONF_POLYGON_PERSON_ENTITY),
            ),
            CONF_POLYGON_STRATEGY_INPUT: (
                polygon.get(CONF_POLYGON_STRATEGY)
                if polygon.get(CONF_POLYGON_STRATEGY)
                in {
                    "adaptive",
                    "majority",
                    "priority",
                    "latest",
                    "median",
                }
                else "majority"
            ),
            CONF_POLYGON_DISTANCE_INPUT: _positive_float_default(
                polygon.get(CONF_POLYGON_DISTANCE_METERS),
                300,
            ),
            CONF_POLYGON_TRACKER_RULES_JSON: _json_default(
                repair_legacy_template_data(polygon.get(CONF_POLYGON_TRACKER_RULES)),
            ),
            CONF_POLYGON_AWAY_STATE_INPUT: (
                _text_default(polygon.get(CONF_POLYGON_AWAY_STATE), "not_home")
                or "not_home"
            ),
            CONF_POLYGON_ESPRESENSE_ANCHORS_JSON: _json_default(
                polygon.get(CONF_POLYGON_ESPRESENSE_ANCHORS)
            ),
        }
    )
    local = entity.get(CONF_LOCAL_PRESENCE)
    defaults[CONF_PRESENCE_ENABLED_INPUT] = bool(local)
    local = local if isinstance(local, Mapping) else {}
    defaults["presence_wifi_entities"] = _stored_entity_ids(local.get("wifi_entities", []))
    for key in ("wifi_ssids", "ble_addresses", "ble_sources"):
        defaults["presence_" + key] = _multiline_list_default(local.get(key, LOCAL_PRESENCE_DEFAULTS[key]))
    for key, minimum, maximum in (("ble_timeout", 10, 3600), ("ble_min_rssi", -127, 0)):
        try:
            value = int(local.get(key, LOCAL_PRESENCE_DEFAULTS[key]))
        except (TypeError, ValueError, OverflowError):
            value = LOCAL_PRESENCE_DEFAULTS[key]
        defaults["presence_" + key] = min(maximum, max(minimum, value))
    dawarich = entity.get(CONF_DAWARICH)
    if not isinstance(dawarich, Mapping):
        dawarich = {}
    dawarich_person = _text_default(dawarich.get(CONF_DAWARICH_PERSON_ENTITY))
    try:
        if dawarich_person and not cv.entity_id(dawarich_person).startswith("person."):
            dawarich_person = ""
    except vol.Invalid:
        dawarich_person = ""
    defaults.update(
        {
            CONF_DAWARICH_ENABLED_INPUT: bool(dawarich),
            CONF_DAWARICH_MEMBER_INPUT: _text_default(dawarich.get(CONF_DAWARICH_MEMBER)),
            CONF_DAWARICH_TEST_INPUT: False,
            CONF_DAWARICH_URL_INPUT: _text_default(dawarich.get(CONF_DAWARICH_URL)),
            CONF_DAWARICH_API_KEY_INPUT: _text_default(
                dawarich.get(CONF_DAWARICH_API_KEY)
            ),
            CONF_DAWARICH_AUTH_MODE_INPUT: (
                dawarich.get(CONF_DAWARICH_AUTH_MODE)
                if dawarich.get(CONF_DAWARICH_AUTH_MODE) in ("bearer", "query") else "bearer"
            ),
            CONF_DAWARICH_POLL_INTERVAL_INPUT: min(3600, max(15, _nonnegative_int_default(
                dawarich.get(CONF_DAWARICH_POLL_INTERVAL) or 60
            ))),
            CONF_DAWARICH_HISTORY_LIMIT_INPUT: min(100, max(1, _nonnegative_int_default(
                dawarich.get(CONF_DAWARICH_HISTORY_LIMIT) or 10
            ))),
            CONF_DAWARICH_VERIFY_SSL_INPUT: _boolean_default(
                dawarich.get("verify_ssl"), False
            ),
            CONF_DAWARICH_REQUEST_TIMEOUT_INPUT: min(60, max(5, _nonnegative_int_default(
                dawarich.get("request_timeout") or 15
            ))),
            CONF_DAWARICH_INCLUDE_VISITS_INPUT: _boolean_default(
                dawarich.get("include_visits"), True
            ),
            CONF_DAWARICH_VISIT_LOOKBACK_DAYS_INPUT: min(365, max(1, _nonnegative_int_default(
                dawarich.get("visit_lookback_days") or 30
            ))),
            CONF_DAWARICH_MAX_AGE_SECONDS_INPUT: min(86400, max(60, _nonnegative_int_default(
                dawarich.get("max_age_seconds") or 86400
            ))),
            CONF_DAWARICH_MAX_ACCURACY_INPUT: min(10000, max(1, _nonnegative_int_default(
                dawarich.get("max_accuracy") or 200
            ))),
            CONF_DAWARICH_PERSON_INPUT: dawarich_person,
            CONF_PRESENCE_CLASSIFICATION: _boolean_default(
                entity.get(CONF_PRESENCE_CLASSIFICATION), False
            ),
        }
    )
    domain_options = {
        key: value
        for key, value in entity.items()
        if key not in _DOMAIN_OPTION_RESERVED_KEYS
    }
    if platform == "camera":
        for field in CAMERA_PATROL_FORM_FIELDS:
            if field in domain_options:
                defaults[field] = domain_options.pop(field)
    if platform == "alarm_control_panel" and CONF_ALARM_CODE in domain_options:
        defaults[CONF_ALARM_CODE] = domain_options.pop(CONF_ALARM_CODE)
    if platform == "sensor":
        for key, default in meter.DEFAULTS.items():
            field = meter.PREFIX + key
            defaults[field] = domain_options.pop(field, default)
    if platform == "climate":
        defaults[CONF_CLIMATE_TEMPERATURE_STEP_INPUT] = (
            _climate_temperature_step_default(defaults)
        )
        defaults.update(
            {
                key: value
                for key, value in domain_options.items()
                if key in CLIMATE_FORM_FIELDS
            }
        )
        domain_options = {
            key: value
            for key, value in domain_options.items()
            if key not in CLIMATE_FORM_FIELDS
        }
    elif platform == "fan":
        defaults.update(
            {
                key: value
                for key, value in domain_options.items()
                if key in FAN_FORM_FIELDS
            }
        )
        domain_options = {
            key: value
            for key, value in domain_options.items()
            if key not in FAN_FORM_FIELDS
        }
    elif platform == "humidifier":
        defaults.update(
            {
                key: value
                for key, value in domain_options.items()
                if key in HUMIDIFIER_FORM_FIELDS
            }
        )
        domain_options = {
            key: value
            for key, value in domain_options.items()
            if key not in HUMIDIFIER_FORM_FIELDS
        }
    elif platform == "light":
        defaults[CONF_MATTER_LIGHT_TYPE] = domain_options.pop(
            CONF_MATTER_LIGHT_TYPE,
            "dimmable",
        )
        from .light import light_command_options

        defaults.update(light_command_options(domain_options, repair=True))
        for key in LIGHT_COMMAND_OPTIONS:
            domain_options.pop(key, None)
        for key in (CONF_LIGHT_RESPONSE_DELAY, CONF_LIGHT_RESPONSE_RETRIES,
                    CONF_LIGHT_IGNORE_UNRESPONSIVE):
            if key in domain_options:
                defaults[key] = domain_options.pop(key)
    elif platform == "air_quality":
        # This is a pending step answer, not persisted configuration. Restoring
        # it here skips the dedicated editor and can overwrite a changed Jinja
        # template with the previously selected fixed level.
        defaults.pop(CONF_MATTER_AIR_QUALITY, None)
        if CONF_AIR_QUALITY_LOGIC in entity:
            defaults[CONF_AIR_QUALITY_LOGIC] = _mapping_or_empty(entity[CONF_AIR_QUALITY_LOGIC])
    elif platform == "binary_sensor":
        motion_hold_minutes = domain_options.pop(CONF_MOTION_HOLD_MINUTES, None)
        if motion_hold_minutes is not None:
            defaults[CONF_MOTION_HOLD_MINUTES] = motion_hold_minutes
        detection_logic = domain_options.pop(CONF_MOTION_DETECTION_LOGIC, None)
        if detection_logic is not None:
            defaults[CONF_MOTION_DETECTION_LOGIC] = detection_logic
    defaults[CONF_DOMAIN_OPTIONS_JSON] = _json_default(domain_options)
    if platform == "sensor" and CONF_AIR_QUALITY_LOGIC in entity:
        defaults[CONF_AIR_QUALITY_LOGIC] = _mapping_or_empty(entity[CONF_AIR_QUALITY_LOGIC])
    profile = entity.get(CONF_AUTO_HELPER)
    if isinstance(profile, Mapping) and profile.get(CONF_SOURCE_DEVICE_COPY) is True:
        defaults[CONF_SOURCE_DEVICE_COPY] = True
    return defaults


class _FlowErrors(dict[str, str]):
    """Config-flow errors that leave an actionable log record."""

    def __init__(self, flow: Any, step: str) -> None:
        super().__init__()
        self._flow = type(flow).__name__
        self._step = step
        entry = getattr(flow, "config_entry", None)
        self._entry_id = getattr(entry, "entry_id", None)

    def __setitem__(self, field: str, error: str) -> None:
        _LOGGER.error(
            "Virtual Layer config-flow validation error "
            "(flow=%s, step=%s, entry_id=%s, field=%s, error=%s)",
            self._flow,
            self._step,
            self._entry_id or "new",
            field,
            error,
        )
        super().__setitem__(field, error)

    def update(self, *args: Any, **kwargs: str) -> None:
        """Preserve logging when an initial error mapping is supplied."""
        values = dict(*args, **kwargs)
        for field, error in values.items():
            self[field] = error


def _flow_errors(flow: Any, step: str, initial: Mapping[str, str] | None = None):
    """Create a logging error mapping for a config-flow form."""
    errors = _FlowErrors(flow, step)
    if initial:
        errors.update(initial)
    return errors


def _log_unhandled_flow_errors(cls):
    """Log exceptions that would otherwise become an opaque UI error."""
    for name, method in list(vars(cls).items()):
        if not name.startswith("async_step_") or not inspect.iscoroutinefunction(
            method
        ):
            continue

        @wraps(method)
        async def logged_step(self, *args, __method=method, __name=name, **kwargs):
            try:
                return await __method(self, *args, **kwargs)
            except Exception:
                entry = getattr(self, "config_entry", None)
                user_input = args[0] if args else kwargs.get("user_input")
                input_keys = (
                    sorted(str(key) for key in user_input)
                    if isinstance(user_input, Mapping)
                    else []
                )
                _LOGGER.exception(
                    "Unhandled Virtual Layer config-flow error "
                    "(flow=%s, step=%s, entry_id=%s, input_keys=%s)",
                    type(self).__name__,
                    __name.removeprefix("async_step_"),
                    getattr(entry, "entry_id", None) or "new",
                    input_keys,
                )
                raise

        setattr(cls, name, logged_step)
    return cls


def _dawarich_entry_defaults(entry):
    """Read the upstream Dawarich component's config-entry contract only."""
    values = {**entry.data, **entry.options}
    host = values.get("host")
    key = values.get("api_key")
    if not isinstance(host, str) or not isinstance(key, str):
        return {}
    # Upstream stores host:port, with TLS separate; never copy its runtime
    # coordinator, telemetry, or unrelated options into tracker configuration.
    url = host if "://" in host else ("https://" if values.get("ssl") is True else "http://") + host
    try:
        config = normalize_dawarich_config({"url": url, "api_key": key})
    except vol.Invalid:
        return {}
    return {CONF_DAWARICH_URL_INPUT: config["url"], CONF_DAWARICH_API_KEY_INPUT: config["api_key"]}


def _tracker_settings_schema(defaults):
    schema = _entity_schema({**defaults, CONF_PLATFORM: "device_tracker"})
    return vol.Schema({key: value for key, value in schema.schema.items()
                       if key.schema in {CONF_DAWARICH_SETTINGS, CONF_LOCAL_PRESENCE_SETTINGS}})


class _TrackerSettingsFlow:
    """Keep connection/presence details ahead of the common entity editor."""

    def _tracker_needs_settings(self, defaults):
        return (defaults or {}).get(CONF_PLATFORM) == "device_tracker" and not getattr(self, "_tracker_settings_done", False)

    async def _async_tracker_start(self, edit=False):
        self._tracker_edit = edit
        defaults = self._entity_defaults or {}
        if not edit and defaults.get(CONF_DAWARICH_ENABLED_INPUT) and not defaults.get(CONF_DAWARICH_URL_INPUT):
            self._dawarich_connections = {
                entry.entry_id: entry for entry in self.hass.config_entries.async_entries("dawarich")
                if _dawarich_entry_defaults(entry)
            }
            if len(self._dawarich_connections) > 1:
                return await self.async_step_dawarich_connection()
            if self._dawarich_connections:
                defaults.update(_dawarich_entry_defaults(next(iter(self._dawarich_connections.values()))))
        self._entity_defaults = defaults
        return await self.async_step_tracker_settings()

    async def async_step_dawarich_connection(self, user_input=None):
        entries = getattr(self, "_dawarich_connections", {})
        errors = {}
        if user_input is not None:
            selected = user_input.get("dawarich_connection")
            entry = self.hass.config_entries.async_get_entry(selected) if selected in entries else None
            values = _dawarich_entry_defaults(entry) if entry is not None else {}
            if selected == "manual" or values:
                self._entity_defaults.update(values)
                return await self.async_step_tracker_settings()
            errors["dawarich_connection"] = "invalid_dawarich_config"
        return self.async_show_form(step_id="dawarich_connection", errors=errors, data_schema=vol.Schema({
            vol.Required("dawarich_connection", default="manual"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=[{"value": "manual", "label": "Enter manually"}, *[
                    {"value": entry_id, "label": entry.title} for entry_id, entry in entries.items()
                ]], translation_key="dawarich_connection")
            )
        }))

    async def async_step_tracker_settings(self, user_input=None):
        defaults = self._entity_defaults or {}
        errors = _flow_errors(self, "tracker_settings")
        if user_input is not None:
            submitted = _flatten_entity_form_sections(user_input)
            defaults = {**defaults, **submitted}
            # Validate only this step. The common editor may not yet have a
            # name, entity ID, templates, polygons, or target Device.
            validation = _flatten_entity_form_sections(_entity_schema({
                CONF_PLATFORM: "device_tracker", CONF_ENTITY_NAME: "Tracker", CONF_DEVICE_NAME: "Tracker",
            })({}))
            try:
                settings = _flatten_entity_form_sections(_tracker_settings_schema(defaults)({}))
                validation.update(settings)
                _, entity = _build_entity_config(validation, validate_platform=False)
                if settings.get(CONF_DAWARICH_TEST_INPUT) and entity.get(CONF_DAWARICH):
                    config = entity[CONF_DAWARICH]
                    person = self.hass.states.get(config[CONF_DAWARICH_PERSON_ENTITY]) if config[CONF_DAWARICH_PERSON_ENTITY] else None
                    await DawarichClient(async_get_clientsession(self.hass), config).async_fetch(
                        person.name if person else "", include_visit=False,
                    )
            except InvalidFieldValue as err:
                errors[err.field_name] = err.error_code
            except vol.Invalid as err:
                # Invalid saved/submitted selector values must reopen the form,
                # not escape as an unknown error before field validation runs.
                field = next((part for part in reversed(err.path)
                              if isinstance(part, str) and part in defaults), "base")
                errors[field] = ("invalid_local_presence" if field.startswith("presence_")
                                 else "invalid_dawarich_config")
            except DawarichError as err:
                field = (
                    CONF_DAWARICH_API_KEY_INPUT if err.code == "invalid_auth"
                    else CONF_DAWARICH_MEMBER_INPUT if err.code in {"member_not_found", "ambiguous_member"}
                    else CONF_DAWARICH_TEST_INPUT
                )
                errors[field] = "dawarich_" + err.code
            if not errors:
                defaults.update(settings)
                defaults[CONF_DAWARICH_TEST_INPUT] = False
                self._entity_defaults = defaults
                self._tracker_settings_done = True
                return await (self.async_step_edit_entity() if getattr(self, "_tracker_edit", False) else self.async_step_entity())
        self._entity_defaults = defaults
        return self.async_show_form(step_id="tracker_settings", data_schema=_tracker_settings_schema(defaults), errors=errors)


class _AirQualityLogicFlow:
    """Share recipe steps across initial setup, options-add and options-edit."""

    def _aq_automatic_recipe(self, recipe):
        """Use the same prefill for creation, reset and final regeneration."""
        recipe = aq_options.automatic_recipe(recipe["sources"],
            [self.hass.states.get(item) for item in recipe["sources"]], recipe)
        if recipe.get("scope") == "combined" and not recipe["measurements"]:
            originals = _stored_entity_ids(self._entity_defaults.get(CONF_SOURCE_ENTITIES_TEXT))
            values, _ = aq_options.prefill_measurement(
                {"mode": "measurement", "sources": recipe["sources"]},
                [self.hass.states.get(item) for item in originals])
            if "thresholds" in values:
                recipe["measurements"] = [aq_options.normalize(values)]
        return recipe

    async def async_step_air_quality_scope(self, user_input=None):
        """Choose explicit measurement-result or independent-source semantics."""
        pending = self._aq_pending
        sensor = self._entity_defaults.get(CONF_PLATFORM) == "sensor"
        scopes = ("combined", "sources", "leaves") if sensor else ("sources", "leaves")
        errors = {}
        if user_input is not None:
            try:
                scope = user_input["scope"]
                if scope not in scopes:
                    raise vol.Invalid("Invalid scope")
                sources = user_input.get("sources", pending.get("source_roots", pending.get("sources", [])))
                if not isinstance(sources, list):
                    raise vol.Invalid("Invalid sources")
                sources = aq_options.normalize({"mode": "automatic", "sources": sources})["sources"]
                roots = list(sources)
                if scope == "combined":
                    defaults = self._entity_defaults
                    parent_id = defaults.get(ATTR_ENTITY_ID) or _default_virtual_entity_id_for_sources(
                        "sensor", defaults.get(CONF_ENTITY_NAME, ""),
                        _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)), defaults.get(CONF_DEVICE_NAME, ""))
                    sources = [cv.entity_id(parent_id)]
                    if pending.get("scope") == "combined":
                        pending = aq_options.rebind_combined(pending, sources[0])
                elif scope == "leaves":
                    graph = {}
                    for entry in self.hass.config_entries.async_entries(COMPONENT_DOMAIN):
                        for records in _mapping_or_empty(entry.options.get(ATTR_DEVICES)).values():
                            if not isinstance(records, list):
                                continue
                            for record in records:
                                if isinstance(record, Mapping) and (record_id := _virtual_entity_id(record)):
                                    graph[record_id] = _stored_entity_ids(record.get(CONF_SOURCE_ENTITIES))
                    sources = aq_options.expand_sources(sources, graph)
                if not sources:
                    raise vol.Invalid("Select a source")
                profiles = [item for item in pending.get("measurements", [])
                            if item.get("sources", [None])[0] in sources]
                self._aq_pending = self._aq_automatic_recipe({**pending, "sources": sources,
                    "source_roots": roots, "measurements": profiles, "scope": scope,
                    "missing": user_input.get("missing", "skip")})
                return await self.async_step_air_quality_source_rules()
            except (KeyError, TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_air_quality_logic"
        return self.async_show_form(step_id="air_quality_scope", errors=errors, data_schema=vol.Schema({
            vol.Required("scope", default=pending.get("scope", "combined" if sensor else "sources")): aq_options.choice(scopes, "air_quality_scope"),
            vol.Optional("sources", default=pending.get("source_roots", pending.get("sources", []))): selector.EntitySelector(selector.EntitySelectorConfig(multiple=True)),
            vol.Required("missing", default=pending.get("missing", "skip")): aq_options.choice(("skip", "unknown"), "air_quality_missing"),
        }))

    async def async_step_air_quality_source_rules(self, user_input=None):
        """Edit one source without replacing any other source's custom profile."""
        pending = self._aq_pending
        errors = {}
        if user_input is not None:
            source = user_input.get("source")
            action = user_input.get("action")
            if action == "continue":
                return await self._aq_finish(pending)
            if source not in pending["sources"] or action not in ("edit", "reset"):
                errors["base"] = "invalid_air_quality_logic"
            else:
                profile = next((item for item in pending.get("measurements", []) if item["sources"] == [source]), None)
                if action == "reset":
                    pending["measurements"] = [item for item in pending.get("measurements", []) if item["sources"] != [source]]
                    self._aq_pending = self._aq_automatic_recipe(pending)
                else:
                    self._aq_profile_parent = pending
                    self._aq_profile_source = source
                    self._aq_pending = dict(profile) if profile else {"mode": "measurement", "sources": [source]}
                    return await self._aq_setup_step()
        choices = [{"value": source, "label": f"{self.hass.states.get(source).name if self.hass.states.get(source) else source} ({source})"}
                   for source in pending["sources"]]
        return self.async_show_form(step_id="air_quality_source_rules", errors=errors, data_schema=vol.Schema({
            vol.Required("source", default=pending["sources"][0]): selector.SelectSelector(selector.SelectSelectorConfig(options=choices)),
            vol.Required("action", default="edit"): aq_options.choice(("edit", "reset", "continue"), "air_quality_source_action"),
        }))

    def _aq_signature(self, defaults, edit=False):
        return (edit, getattr(self, "_edit_selection_key", None) if edit else None,
                defaults.get(CONF_PLATFORM),
                tuple(_stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))))

    def _aq_needs_setup(self, defaults, edit=False):
        return (isinstance(defaults, Mapping)
                and defaults.get(CONF_PLATFORM) in ("sensor", "air_quality")
                and (defaults.get("configure_air_quality_sources") or (
                    defaults.get(CONF_PLATFORM) == "air_quality" and (
                        defaults.get("configure_air_quality_rules")
                        or getattr(self, "_aq_completed", None) != self._aq_signature(defaults, edit)))))

    async def _aq_mode_step(self, user_input=None, *, edit=False):
        defaults = self._entity_defaults or {}
        stored = defaults.get(CONF_AIR_QUALITY_LOGIC)
        if user_input is None and defaults.get("configure_air_quality_sources"):
            self._aq_edit = edit
            try:
                pending = aq_options.normalize(stored)
            except (TypeError, ValueError, vol.Invalid):
                pending = {}
            self._aq_pending = pending if pending.get("mode") == "automatic" else {
                "mode": "automatic", "sources": _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))}
            self._aq_profile_source = None
            return await self.async_step_air_quality_scope()
        if user_input is None and not edit and not defaults.get("configure_air_quality_rules"):
            self._aq_edit = False
            try:
                previous = aq_options.normalize(stored)
            except (TypeError, ValueError, vol.Invalid):
                previous = {}
            return await self._aq_finish({
                **(previous if previous.get("mode") == "automatic" else {}),
                "mode": "automatic",
                "sources": _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)),
            })
        try:
            recipe = aq_options.normalize(stored)
        except (TypeError, ValueError, vol.Invalid):
            level = _matter_air_quality_default(defaults)
            recipe = {"mode": "fixed", "fixed": level} if level != "source" else {"mode": "source"}
            source_ids = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))
            source_states = [self.hass.states.get(item) for item in source_ids]
            if level == "source" and source_states and all(
                state is not None and (
                    state.attributes.get("device_class") in aq_options.QUANTITIES[1:]
                    or (state.entity_id.split(".", 1)[0] in ("sensor", "number")
                        and _source_state_is_number(state.entity_id, state))
                )
                for state in source_states
            ):
                unit = source_states[0].attributes.get("unit_of_measurement") or "unitless"
                unit = aq_options.normalize_unit(unit)
                quantities = {aq_options.infer_quantity(state) for state in source_states}
                quantity = next(iter(quantities)) if len(quantities) == 1 else "any"
                # The formaldehyde profile is always edited and emitted in
                # μg/m³, converting a compatible mg/m³ source as needed.
                if quantity == "formaldehyde":
                    unit = "μg/m³"
                recipe = {"mode": "measurement", "unit": unit if unit in aq_options.UNITS else "unitless",
                          "quantity": quantity if quantity in aq_options.QUANTITIES[1:] else "any"}
            if edit and level == "source" and _native_template_mapping(
                defaults.get(CONF_NATIVE_VALUE_TEMPLATES)
            ).get("air_quality"):
                # Legacy entries have no recipe baseline. Keep their Jinja
                # editable rather than guessing that it can be regenerated.
                recipe = {"mode": "custom"}
        recipe.setdefault("sources", _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT)))
        if (user_input is None and edit and recipe["mode"] == "automatic"
                and not defaults.get("configure_air_quality_rules")):
            self._aq_edit = True
            recipe["sources"] = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))
            return await self._aq_finish(recipe)
        errors = {}
        if user_input is not None:
            mode = user_input.get("mode")
            if mode not in aq_options.MODES:
                errors["mode"] = "invalid_domain_options"
            else:
                self._aq_pending = {**recipe, "mode": mode}
                self._aq_edit = edit
                if mode == "automatic":
                    return await self._aq_finish(self._aq_pending)
                if mode == "custom":
                    return await self._aq_finish({"mode": "custom"})
                if mode == "measurement":
                    return await self._aq_setup_step()
                if mode in ("source", "measurement"):
                    return await self._aq_sources_step()
                return await self._aq_logic_step()
        return self.async_show_form(
            step_id="edit_air_quality" if edit else "air_quality",
            data_schema=aq_options.mode_schema(recipe["mode"]), errors=errors,
        )

    async def _aq_setup_step(self, user_input=None):
        """Validate the compact form using the same source and recipe rules."""
        errors = {}
        if user_input is None:
            self._aq_pending, _ = aq_options.prefill_measurement(
                self._aq_pending,
                [self.hass.states.get(entity_id) for entity_id in self._aq_pending.get("sources", [])],
            )
        if user_input is not None:
            try:
                values = dict(user_input)
                advanced = values.pop("advanced", {})
                if not isinstance(advanced, Mapping):
                    raise vol.Invalid("Invalid advanced settings")
                values.update(advanced)
                if getattr(self, "_aq_profile_source", None) and values.get("sources", [self._aq_profile_source]) != [self._aq_profile_source]:
                    raise vol.Invalid("A source profile cannot change its owner")
                # Retain all input across validation errors, not just sources.
                values = aq_options.measurement_form_values({**self._aq_pending, **values})
                self._aq_pending = dict(values)
                result = await self._aq_sources_step(values)
                errors = result.get("errors", {})
                if not errors:
                    # Retain the live quantity inferred by source validation.
                    values["quantity"] = self._aq_pending.get("quantity", "any")
                    result = await self._aq_logic_step(values)
                    errors = result.get("errors", {})
                    if not errors:
                        return result
            except (TypeError, ValueError, vol.Invalid):
                errors = {"base": "invalid_air_quality_logic"}
        return self.async_show_form(
            step_id="edit_air_quality_setup" if self._aq_edit else "air_quality_setup",
            data_schema=aq_options.setup_schema(self._aq_pending), errors=errors,
            description_placeholders={"profile": aq_options.prefill_measurement(
                self._aq_pending,
                [self.hass.states.get(entity_id) for entity_id in self._aq_pending.get("sources", [])],
            )[1]},
        )

    async def async_step_air_quality_setup(self, user_input=None):
        return await self._aq_setup_step(user_input)

    async def async_step_edit_air_quality_setup(self, user_input=None):
        return await self._aq_setup_step(user_input)

    async def _aq_sources_step(self, user_input=None):
        errors = {}
        mode = self._aq_pending["mode"]
        if user_input is not None:
            try:
                sources = aq_options.normalize_sources(mode, {**self._aq_pending, **user_input})
            except (TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_air_quality_logic"
                self._aq_pending.update(user_input)
            else:
                if mode == "measurement" and not sources["attribute"]:
                    quantities = {
                        aq_options.canonical_quantity(state.attributes.get("device_class"))
                        for entity_id in sources["sources"]
                        if (state := self.hass.states.get(entity_id)) is not None
                        and state.attributes.get("device_class") in aq_options.QUANTITIES[1:]
                    }
                    selected = aq_options.canonical_quantity(sources.get("quantity", "any"))
                    if len(quantities) > 1 or (selected != "any" and quantities and quantities != {selected}):
                        self._aq_pending.update(user_input)
                        return self.async_show_form(
                            step_id="edit_air_quality_sources" if self._aq_edit else "air_quality_sources",
                            data_schema=aq_options.source_schema(mode, self._aq_pending),
                            errors={"base": "mixed_air_quality_measurements"},
                        )
                    if selected == "any" and len(quantities) == 1:
                        sources["quantity"] = next(iter(quantities))
                    try:
                        aq_options.validate_quantity_unit(sources["quantity"], sources["unit"])
                    except vol.Invalid:
                        self._aq_pending.update(sources)
                        return self.async_show_form(
                            step_id="edit_air_quality_sources" if self._aq_edit else "air_quality_sources",
                            data_schema=aq_options.source_schema(mode, self._aq_pending),
                            errors={"base": "invalid_air_quality_logic"},
                        )
                    unit_groups = {
                        "unitless": {"", "AQI"} if sources["quantity"] in ("any", "aqi") else {""},
                        "μg/m³": {"μg/m³", "mg/m³"},
                        "mg/m³": {"μg/m³", "mg/m³"},
                        "ppm": {"ppm", "ppb"},
                        "ppb": {"ppm", "ppb"},
                        "Bq/m³": {"Bq/m³", "pCi/L"},
                        "pCi/L": {"Bq/m³", "pCi/L"},
                    }
                    if sources["quantity"] in aq_options.VOC_QUANTITIES:
                        unit_groups.update({unit: set(aq_options.VOC_MG_FACTORS) for unit in aq_options.VOC_MG_FACTORS})
                    if any(
                        aq_options.normalize_unit(state.attributes.get("unit_of_measurement"))
                        not in unit_groups[sources["unit"]]
                        for entity_id in sources["sources"]
                        if (state := self.hass.states.get(entity_id)) is not None
                        and state.state not in ("unknown", "unavailable")
                    ):
                        self._aq_pending.update(sources)
                        return self.async_show_form(
                            step_id="edit_air_quality_sources" if self._aq_edit else "air_quality_sources",
                            data_schema=aq_options.source_schema(mode, self._aq_pending),
                            errors={"base": "incompatible_air_quality_source_unit"},
                        )
                self._aq_pending.update(sources)
                if mode == "measurement":
                    # Calibration is optional; keep saved coefficients intact.
                    # It remains available from the preview's advanced action.
                    return await self._aq_logic_step()
                return await self._aq_review_step()
        return self.async_show_form(
            step_id="edit_air_quality_sources" if self._aq_edit else "air_quality_sources",
            data_schema=aq_options.source_schema(mode, self._aq_pending), errors=errors,
        )

    async def async_step_air_quality_sources(self, user_input=None):
        return await self._aq_sources_step(user_input)

    async def async_step_edit_air_quality_sources(self, user_input=None):
        return await self._aq_sources_step(user_input)

    async def _aq_review_step(self, user_input=None):
        recipe = aq_options.normalize(self._aq_pending)
        errors = {}
        if user_input is not None:
            action = user_input.get("next_action")
            if action == "continue":
                return await self._aq_finish(recipe)
            if action == "sources" and recipe["mode"] in ("source", "measurement"):
                if recipe["mode"] == "measurement":
                    return await self._aq_setup_step()
                return await self._aq_sources_step()
            if action == "calculation" and recipe["mode"] == "measurement":
                return await self._aq_calculation_step()
            if action == "rules" and recipe["mode"] in ("fixed", "measurement"):
                if recipe["mode"] == "measurement":
                    return await self._aq_setup_step()
                return await self._aq_logic_step()
            if action != "refresh":
                errors["base"] = "invalid_air_quality_logic"
        try:
            result = str(Template(aq_options.generate(recipe), self.hass).async_render()).strip()
        except TemplateError:
            result = "unknown"
            errors["base"] = "invalid_air_quality_logic"
        return self.async_show_form(
            step_id="edit_air_quality_review" if self._aq_edit else "air_quality_review",
            data_schema=aq_options.review_schema(recipe["mode"]), errors=errors,
            description_placeholders={"result": result},
        )

    async def async_step_air_quality_review(self, user_input=None):
        return await self._aq_review_step(user_input)

    async def async_step_edit_air_quality_review(self, user_input=None):
        return await self._aq_review_step(user_input)

    async def _aq_calculation_step(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                calculation = aq_options.normalize_calculation(user_input)
            except (TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_air_quality_logic"
                self._aq_pending.update(user_input)
            else:
                self._aq_pending.update(calculation)
                return await self._aq_logic_step()
        return self.async_show_form(
            step_id="edit_air_quality_calculation" if self._aq_edit else "air_quality_calculation",
            data_schema=aq_options.calculation_schema(self._aq_pending), errors=errors,
        )

    async def async_step_air_quality_calculation(self, user_input=None):
        return await self._aq_calculation_step(user_input)

    async def async_step_edit_air_quality_calculation(self, user_input=None):
        return await self._aq_calculation_step(user_input)

    async def _aq_logic_step(self, user_input=None):
        pending = self._aq_pending
        errors = {}
        if user_input is not None:
            try:
                user_input = dict(user_input)
                calibration = user_input.pop("calibration", {})
                if not isinstance(calibration, Mapping):
                    raise vol.Invalid("Invalid calibration section")
                if pending["mode"] == "measurement" and calibration:
                    user_input.update(aq_options.normalize_calculation({**pending, **calibration}))
                recipe = aq_options.recipe_from_form(pending["mode"], {**pending, **user_input})
                # Compile before allowing the template form to open.
                template = aq_options.generate(recipe)
                if template:
                    Template(template, self.hass).ensure_valid()
            except (TypeError, ValueError, vol.Invalid, TemplateError):
                errors["base"] = "invalid_air_quality_logic"
                self._aq_pending = {**pending, **user_input}
                if pending["mode"] == "measurement":
                    self._aq_pending = aq_options.measurement_form_values(self._aq_pending)
            else:
                self._aq_pending = recipe
                if getattr(self, "_aq_profile_source", None):
                    parent = self._aq_profile_parent
                    parent["measurements"] = [item for item in parent.get("measurements", [])
                                              if item["sources"] != [self._aq_profile_source]] + [recipe]
                    self._aq_pending = parent
                    self._aq_profile_source = None
                    return await self.async_step_air_quality_source_rules()
                return await self._aq_review_step()
        return self.async_show_form(
            step_id="edit_air_quality_logic" if self._aq_edit else "air_quality_logic",
            data_schema=aq_options.threshold_schema(pending["mode"], self._aq_pending), errors=errors,
        )

    async def _aq_finish(self, recipe):
        defaults = _complete_domain_form_defaults(self._entity_defaults or {})
        if recipe["mode"] == "automatic":
            recipe = {**recipe, "per_source": defaults.get(
                "air_quality_per_source", recipe.get("per_source", False)
            )}
            recipe = self._aq_automatic_recipe(recipe)
            if defaults.get(CONF_PLATFORM) == "air_quality" and defaults.get("configure_air_quality_sources"):
                defaults[CONF_SOURCE_ENTITIES_TEXT] = "\n".join(recipe["sources"])
        generated = aq_options.generate(recipe)
        if defaults.get(CONF_PLATFORM) == "sensor":
            defaults[CONF_AIR_QUALITY_LOGIC] = recipe
            defaults["configure_air_quality_sources"] = False
            self._entity_defaults = defaults
            self._aq_completed = self._aq_signature(defaults, self._aq_edit)
            return await (self.async_step_edit_entity() if self._aq_edit else self.async_step_entity())
        native = dict(defaults.get(CONF_NATIVE_VALUE_TEMPLATES, {}))
        old_defaults = (getattr(self, "_edit_current_defaults", None) or defaults) if self._aq_edit else defaults
        old_recipe = old_defaults.get(CONF_AIR_QUALITY_LOGIC, {})
        old_recipe = old_recipe if isinstance(old_recipe, Mapping) else {}
        if recipe["mode"] == "automatic":
            # Only replace recognized generated availability helpers, never a
            # separately customized expression or a keep-current policy.
            candidates = {""}
            for source_ids in (recipe["sources"], old_recipe.get("sources", []),
                               _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES_TEXT))):
                if not source_ids:
                    continue
                candidates.update("{{ " + joiner.join(
                    f"states({item!r}) not in ['unknown', 'unavailable']" for item in source_ids
                ) + " }}" for joiner in (" and ", " or "))
                candidates.add("{{ ([" + ", ".join(f"states({item!r}) | is_number" for item in source_ids)
                               + "] | select | list | count) > 0 }}")
            if (defaults.get(CONF_AVAILABILITY_TEMPLATE, "") in candidates
                    and getattr(self, "_edit_helper_update_mode", HELPER_UPDATE_AUTO) != HELPER_UPDATE_KEEP):
                joiner = " and " if recipe.get("missing") == "unknown" else " or "
                defaults[CONF_AVAILABILITY_TEMPLATE] = "{{ " + (joiner.join(
                    f"states({item!r}) not in ['unknown', 'unavailable']" for item in recipe["sources"]
                ) or "true") + " }}"
        old_template = _native_template_mapping(old_defaults.get(CONF_NATIVE_VALUE_TEMPLATES)).get("air_quality", "")
        policy = getattr(self, "_edit_helper_update_mode", HELPER_UPDATE_AUTO) if self._aq_edit else HELPER_UPDATE_AUTO
        customized = bool(old_template and (
            old_recipe.get("mode") == "custom" or (
                old_recipe.get("generated_template")
                and old_template != old_recipe["generated_template"]
            )
        ))
        preserve = self._aq_edit and (policy == HELPER_UPDATE_KEEP or (
            policy != HELPER_UPDATE_FORCE and customized
        ))
        if recipe["mode"] == "custom" or preserve:
            native["air_quality"] = old_template or native.get("air_quality") or "{{ 'unknown' }}"
        elif generated:
            native["air_quality"] = generated
        recipe = {**recipe, "generated_template": generated}
        defaults[CONF_AIR_QUALITY_LOGIC] = recipe
        defaults[CONF_NATIVE_VALUE_TEMPLATES] = native
        # The recipe has already populated the editable template. A stale
        # legacy dropdown must never override edits made on the next screen.
        defaults.pop(CONF_MATTER_AIR_QUALITY, None)
        defaults["configure_air_quality_rules"] = False
        defaults["configure_air_quality_sources"] = False
        self._entity_defaults = defaults
        self._aq_completed = self._aq_signature(defaults, self._aq_edit)
        if self._aq_edit:
            return await self.async_step_edit_entity()
        return await self.async_step_entity()

    async def async_step_air_quality_logic(self, user_input=None):
        return await self._aq_logic_step(user_input)

    async def async_step_edit_air_quality_logic(self, user_input=None):
        return await self._aq_logic_step(user_input)


class _CopyDeviceFlow:
    """Create independent virtual entities from one registry device atomically."""

    def _copy_device_sources(self, device_id):
        return sorted(
            entry.entity_id
            for entry in er.async_entries_for_device(er.async_get(self.hass), device_id)
            if not entry.disabled_by
            and entry.platform != COMPONENT_DOMAIN
            and entry.domain in VIRTUAL_ENTITY_DOMAINS
            and self.hass.states.get(entry.entity_id) is not None
        )

    async def async_step_copy_device(self, user_input=None):
        errors = {}
        self._copy_device_pending = None
        if user_input is not None:
            if CONF_DEVICE_NAME in user_input:
                self._copy_device_name = user_input[CONF_DEVICE_NAME]
            device = dr.async_get(self.hass).async_get(user_input.get(CONF_SOURCE_DEVICE, ""))
            if device and self._copy_device_sources(device.id):
                self._copy_source_device = device.id
                self._copy_device_name = getattr(self, "_copy_device_name", None) or (
                    f"{device.name_by_user or device.name or 'Device'} Virtual"
                )
                return await self.async_step_copy_device_entities()
            errors[CONF_SOURCE_DEVICE] = "no_device_entities"
        return self.async_show_form(
            step_id="copy_device",
            data_schema=vol.Schema({
                vol.Required(CONF_SOURCE_DEVICE, description={
                    "suggested_value": (user_input or {}).get(CONF_SOURCE_DEVICE),
                }): selector.DeviceSelector(),
            }),
            errors=errors,
        )

    def _copy_source_identity(self, source):
        """Detect removal/replacement/moving of a selected registry entry."""
        entry = er.async_get(self.hass).async_get(source)
        return (entry.id, entry.unique_id, entry.platform, entry.device_id) if entry else None

    def _copy_device_form(self, defaults, errors=None, failed_source=""):
        sources = self._copy_device_sources(self._copy_source_device)
        self._copy_device_name = defaults.get(CONF_DEVICE_NAME, "")
        if not sources:
            self._copy_device_pending = None
            return self.async_show_form(
                step_id="copy_device",
                data_schema=vol.Schema({vol.Required(CONF_SOURCE_DEVICE): selector.DeviceSelector()}),
                errors={"base": "device_sources_changed"},
            )
        # Retain stale selections so the user can see and remove them. The
        # live membership check on submit remains authoritative.
        selected = _stored_entity_ids(defaults.get(CONF_SOURCE_ENTITIES))
        return self.async_show_form(
            step_id="copy_device_entities",
            data_schema=vol.Schema({
                vol.Required(CONF_DEVICE_NAME, default=defaults.get(CONF_DEVICE_NAME, "")): str,
                vol.Required(CONF_SOURCE_ENTITIES, default=selected):
                    selector.EntitySelector(selector.EntitySelectorConfig(
                        include_entities=list(dict.fromkeys([*sources, *selected])), multiple=True,
                    )),
            }), errors=errors or {},
            description_placeholders={"failed_source": failed_source},
        )

    async def async_step_copy_device_entities(self, user_input=None):
        self._copy_device_pending = None
        device = dr.async_get(self.hass).async_get(getattr(self, "_copy_source_device", ""))
        if device is None:
            return await self.async_step_copy_device()
        sources = self._copy_device_sources(device.id)
        errors = {}
        failed_source = ""
        if user_input is not None:
            selected = _stored_entity_ids(user_input.get(CONF_SOURCE_ENTITIES))
            name = _text_default(user_input.get(CONF_DEVICE_NAME)).strip()
            if not name:
                errors[CONF_DEVICE_NAME] = "required"
            elif not selected or not set(selected).issubset(sources):
                errors[CONF_SOURCE_ENTITIES] = "no_device_entities"
            else:
                try:
                    is_options = isinstance(self, config_entries.OptionsFlow)
                    if not is_options:
                        await self.validate_input({ATTR_GROUP_NAME: name})
                    metadata = _build_device_config({
                        CONF_DEVICE_NAME: name,
                        CONF_DEVICE_MANUFACTURER: device.manufacturer,
                        CONF_DEVICE_MODEL: device.model,
                        CONF_DEVICE_SW_VERSION: device.sw_version,
                        CONF_DEVICE_HW_VERSION: device.hw_version,
                    }, name, self.hass)
                    reserved = {entry.entity_id for entry in er.async_get(self.hass).entities.values()}
                    reserved.update(state.entity_id for state in self.hass.states.async_all())
                    reserved.update(
                        entity_id
                        for entry in self.hass.config_entries.async_entries(COMPONENT_DOMAIN)
                        for entity in _iter_option_entities(entry.options)
                        if (entity_id := _virtual_entity_id(entity))
                    )
                    identities = {source: self._copy_source_identity(source) for source in selected}
                    entities = []
                    for source in selected:
                        failed_source = source
                        defaults = _reference_entity_defaults(
                            self.hass, [source], target_platform=source.split('.', 1)[0],
                            mirror_source=True,
                        )
                        defaults[CONF_DEVICE_NAME] = name
                        defaults.setdefault(CONF_INITIAL_AVAILABILITY, True)
                        defaults.setdefault(CONF_PERSISTENT, True)
                        defaults = _complete_domain_form_defaults(defaults)
                        defaults[ATTR_ENTITY_ID] = _regenerated_entity_id(
                            defaults[CONF_PLATFORM], source.split('.', 1)[1] + '_virtual', reserved,
                        )
                        reserved.add(defaults[ATTR_ENTITY_ID])
                        _, entity = await _async_build_entity_config(self.hass, defaults)
                        _set_auto_helper_profile(entity, defaults, defaults)
                        entities.append(entity)
                    self._copy_device_pending = {
                        "input": {CONF_DEVICE_NAME: name, CONF_SOURCE_ENTITIES: selected},
                        "metadata": metadata, "entities": entities, "identities": identities,
                    }
                    return await self.async_step_copy_device_review()
                except GroupNameAlreadyUsed:
                    errors[CONF_DEVICE_NAME] = "group_name_used"
                except MissingGroupName:
                    errors[CONF_DEVICE_NAME] = "required"
                except (InvalidDomainOptions, InvalidTemplate, InvalidJson,
                        InvalidEntityReference, InvalidEntityId, EntityIdAlreadyUsed,
                        InvalidFieldValue, MissingEntityName, KeyError,
                        ValueError, TypeError, OverflowError, RecursionError, vol.Invalid):
                    errors["base"] = "device_copy_failed"
        defaults = user_input or {CONF_DEVICE_NAME: self._copy_device_name, CONF_SOURCE_ENTITIES: sources}
        return self._copy_device_form(defaults, errors, failed_source)

    async def async_step_copy_device_review(self, user_input=None):
        """Commit precisely the reviewed batch against the latest options."""
        pending = getattr(self, "_copy_device_pending", None)
        if not pending:
            return await self.async_step_copy_device()
        defaults = pending["input"]
        sources = defaults[CONF_SOURCE_ENTITIES]
        if (dr.async_get(self.hass).async_get(self._copy_source_device) is None
                or not set(sources).issubset(self._copy_device_sources(self._copy_source_device))
                or any(self._copy_source_identity(source) != pending["identities"][source]
                       for source in sources)):
            self._copy_device_pending = None
            return self._copy_device_form(defaults, {"base": "device_sources_changed"})
        if user_input is not None:
            if user_input.get(CONF_ACTION) == "edit":
                return self._copy_device_form(defaults)
            if user_input.get(CONF_ACTION) == "change_device":
                return await self.async_step_copy_device()
            is_options = isinstance(self, config_entries.OptionsFlow)
            try:
                if not is_options:
                    await self.validate_input({ATTR_GROUP_NAME: defaults[CONF_DEVICE_NAME]})
                # No await between final validation and commit. Never reuse an
                # options snapshot taken before asynchronous template building.
                for entity in pending["entities"]:
                    _validate_virtual_entity_id_available(self.hass, entity)
                    _validate_virtual_dependency_cycle(self.hass, entity)
                options = _plain_options(self.config_entry.options) if is_options else {}
                for entity in pending["entities"]:
                    options = _append_ui_entity(
                        options, defaults[CONF_DEVICE_NAME], entity, pending["metadata"],
                    )
            except GroupNameAlreadyUsed:
                self._copy_device_pending = None
                return self._copy_device_form(defaults, {CONF_DEVICE_NAME: "group_name_used"})
            except (EntityIdAlreadyUsed, InvalidEntityReference):
                self._copy_device_pending = None
                return self._copy_device_form(defaults, {"base": "device_sources_changed"})
            self._copy_device_pending = None
            if is_options:
                return self.async_create_entry(data=options)
            return self.async_create_entry(
                title=defaults[CONF_DEVICE_NAME],
                data={ATTR_GROUP_NAME: defaults[CONF_DEVICE_NAME]}, options=options,
            )
        summary = "\n".join(
            f"- `{source}` → `{entity[ATTR_ENTITY_ID]}`"
            for source, entity in zip(sources, pending["entities"], strict=True)
        )
        return self.async_show_form(
            step_id="copy_device_review", data_schema=vol.Schema({
                vol.Required(CONF_ACTION, default="create"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["create", "edit", "change_device"],
                        translation_key="copy_device_review_action",
                    ),
                ),
            }),
            description_placeholders={
                "device_name": defaults[CONF_DEVICE_NAME],
                "entity_count": str(len(sources)), "entities": summary,
            },
        )


@_log_unhandled_flow_errors
class VirtualFlowHandler(MeterFlow, FusionFlow, _CopyDeviceFlow, _TrackerSettingsFlow, _AirQualityLogicFlow, config_entries.ConfigFlow, domain=COMPONENT_DOMAIN):
    """Virtual Layer config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending_data: dict[str, Any] | None = None
        self._pending_title: str | None = None
        self._entity_defaults: dict[str, Any] | None = None
        self._reference_defaults: dict[str, Any] = {}
        self._source_entities: list[str] = []
        self._add_use_template_helper = True
        self._boiler_calibration_configured = False
        self._matter_fan_levels: tuple[int, ...] = ()
        self._matter_fan_level_sources: dict[str, tuple[int, ...]] = {}
        self._matter_fan_speed_source: str | None = None
        self._fan_source_role_choices: dict[str, tuple[str, ...]] = {}
        self._fan_source_roles: dict[str, str] = {}
        self._motion_hold_configured = False

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Create the options flow."""
        return VirtualOptionsFlowHandler()

    async def validate_input(self, user_input, current_entry=None):
        group_name = _normalized_group_name(user_input.get(ATTR_GROUP_NAME, ""))
        for entry in self.hass.config_entries.async_entries(COMPONENT_DOMAIN):
            if current_entry and entry.entry_id == current_entry.entry_id:
                continue
            existing_group_name = str(entry.data.get(ATTR_GROUP_NAME, "")).strip()
            if existing_group_name == group_name:
                raise GroupNameAlreadyUsed

        if current_entry:
            return {
                "title": group_name,
                ATTR_GROUP_NAME: group_name,
            }

        for group in self.hass.data.get(COMPONENT_DOMAIN, {}):
            _LOGGER.debug(f"checking {group}")
            if str(group).strip() == group_name:
                raise GroupNameAlreadyUsed
        return {
            "title": group_name,
            ATTR_GROUP_NAME: group_name,
        }

    async def async_step_user(self, user_input=None):
        await async_get_catalog(self.hass)
        _LOGGER.debug("Starting Virtual Layer user configuration step")

        errors = _flow_errors(self, "user")
        if user_input is not None:
            profile = user_input.get("device_group_type", "virtual_device")
            if profile == "geojson_group":
                return await self.async_step_geojson_group()
            # Existing flows and saved integrations keep their original flags.
            if profile == "presence_fusion":
                user_input = {**user_input, "presence_fusion": True}
            if user_input.get(CONF_SOURCE_DEVICE) and not user_input.get("presence_fusion"):
                return await self.async_step_copy_device({
                    CONF_SOURCE_DEVICE: user_input[CONF_SOURCE_DEVICE],
                    CONF_DEVICE_NAME: user_input.get(ATTR_GROUP_NAME),
                })
            try:
                info = await self.validate_input(user_input)
                self._pending_title = info["title"]
                self._pending_data = {
                    ATTR_GROUP_NAME: info[ATTR_GROUP_NAME],
                }
                if user_input.get("presence_fusion"):
                    return await self.async_step_fusion()
                if user_input.get(CONF_ADD_FIRST_ENTITY):
                    return await self.async_step_entity_source()

                return self.async_create_entry(
                    title=self._pending_title,
                    data=self._pending_data,
                    options={ATTR_DEVICES: {}, ATTR_DEVICE_ATTRIBUTES: {}},
                )
            except GroupNameAlreadyUsed:
                errors["base"] = "group_name_used"
            except MissingGroupName:
                errors[ATTR_GROUP_NAME] = "required"

        defaults = user_input or {}

        return self.async_show_form(
            step_id="user",
            data_schema=_setup_schema(defaults),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        """Reconfigure group metadata."""
        entry = self._get_reconfigure_entry()
        if entry.data.get("geojson_group"):
            return self.async_abort(reason="geojson_group_fixed")
        errors = _flow_errors(self, "reconfigure")

        if user_input is not None:
            try:
                await self.validate_input(user_input, current_entry=entry)
                old_group_name = entry.data[ATTR_GROUP_NAME]
                new_group_name = _normalized_group_name(user_input[ATTR_GROUP_NAME])
                await _rename_meta_data(self.hass, old_group_name, new_group_name)
                return self.async_update_reload_and_abort(
                    entry,
                    title=new_group_name,
                    data_updates={
                        ATTR_GROUP_NAME: new_group_name,
                    },
                )
            except GroupNameAlreadyUsed:
                errors["base"] = "group_name_used"
            except MissingGroupName:
                errors[ATTR_GROUP_NAME] = "required"

        defaults = user_input or {
            ATTR_GROUP_NAME: entry.data[ATTR_GROUP_NAME],
        }

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_setup_schema(defaults, include_entity_toggle=False),
            errors=errors,
        )

    async def async_step_entity_source(self, user_input=None):
        """Choose an existing entity to prefill a new virtual entity."""
        errors = _flow_errors(self, "entity_source")
        if user_input is not None:
            self._boiler_calibration_configured = False
            try:
                preset = _tracker_creation_defaults(user_input)
                if preset is not None:
                    self._reference_defaults = {}
                    self._source_entities = _stored_entity_ids(preset.get(CONF_SOURCE_ENTITIES_TEXT))
                    self._entity_defaults = preset
                    return await self.async_step_entity()
                self._source_entities = _normalize_reference_entity_ids(
                    user_input.get(CONF_REFERENCE_ENTITY_ID),
                )
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._source_entities,
                )
                if self._reference_defaults:
                    if (
                        len(self._source_entities) > 1
                        and self._reference_defaults[CONF_PLATFORM] == "sensor"
                        and _sensor_conversion_choices(self._source_entities)
                    ):
                        if not _sensor_conversion_choices(
                            self._source_entities, self.hass
                        ):
                            if _sensor_state_sources_support_numeric_conversion(
                                self._source_entities, self.hass
                            ):
                                errors["base"] = "incompatible_sensor_sources"
                            else:
                                return await self.async_step_entity_helper()
                        else:
                            return await self.async_step_sensor_conversion()
                        return self.async_show_form(
                            step_id="entity_source",
                            data_schema=_reference_entity_schema(creation=True),
                            errors=errors,
                        )
                    if len(self._source_entities) == 1 or _has_entity_type_choice(
                        self._source_entities,
                        self._reference_defaults[CONF_PLATFORM],
                    ):
                        return await self.async_step_entity_type()
                    return await self.async_step_entity_helper()
                self._entity_defaults = {}
                return await self.async_step_entity()
            except (
                InvalidEntityReference,
                KeyError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
                vol.Invalid,
            ) as err:
                _LOGGER.exception(
                    "Unable to build defaults for selected source entities "
                    "(flow=%s, step=entity_source): %s",
                    type(self).__name__,
                    err,
                )
                errors[CONF_REFERENCE_ENTITY_ID] = "invalid_entity_id"

        return self.async_show_form(
            step_id="entity_source",
            data_schema=_reference_entity_schema(
                creation=True,
                creation_kind=(user_input or {}).get("tracker_creation", "standard"),
                entity_ids=_stored_entity_ids((user_input or {}).get(CONF_REFERENCE_ENTITY_ID)),
            ),
            errors=errors,
        )

    async def async_step_entity_type(self, user_input=None):
        """Choose the virtual entity domain for selected sources."""
        if not self._source_entities or not self._reference_defaults:
            return await self.async_step_entity_source()

        errors = _flow_errors(self, "entity_type")
        inferred_platform = self._reference_defaults[CONF_PLATFORM]
        if user_input is not None:
            try:
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._source_entities,
                    user_input[CONF_TARGET_ENTITY_TYPE],
                )
                if self._reference_defaults[
                    CONF_PLATFORM
                ] == "sensor" and _sensor_conversion_choices(self._source_entities):
                    choices = _sensor_conversion_choices(
                        self._source_entities, self.hass
                    )
                    if not choices:
                        if not _sensor_state_sources_support_numeric_conversion(
                            self._source_entities, self.hass
                        ) and all(e.startswith("sensor.") for e in self._source_entities):
                            return await self.async_step_entity_helper()
                        errors["base"] = "incompatible_sensor_sources"
                    else:
                        return await self.async_step_sensor_conversion()
                    return self.async_show_form(
                        step_id="entity_type",
                        data_schema=_entity_type_schema(
                            self._source_entities, inferred_platform
                        ),
                        errors=errors,
                    )
                return await self.async_step_entity_helper()
            except InvalidEntityReference:
                errors["base"] = "source_unavailable"

        return self.async_show_form(
            step_id="entity_type",
            data_schema=_entity_type_schema(
                self._source_entities,
                inferred_platform,
            ),
            errors=errors,
        )

    async def async_step_sensor_conversion(self, user_input=None):
        """Choose a typed control-domain value for a virtual sensor."""
        choices = _sensor_conversion_choices(self._source_entities, self.hass)
        if not choices:
            return await self.async_step_entity_source()
        errors = _flow_errors(self, "sensor_conversion")
        if user_input is not None:
            choice = _selected_sensor_conversion_choice(
                self._source_entities, self.hass, user_input, choices
            )
            if choice is not None:
                self._reference_defaults = _apply_sensor_conversion_defaults(
                    self.hass,
                    self._reference_defaults,
                    choice,
                    user_input.get(
                        CONF_SENSOR_AGGREGATION,
                        SENSOR_AGGREGATION_AVERAGE,
                    ),
                )
                return await self.async_step_entity_helper()
            errors["base"] = "incompatible_sensor_sources"
        return self.async_show_form(
            step_id="sensor_conversion",
            data_schema=_sensor_conversion_schema(choices, submitted=user_input),
            errors=errors,
        )

    async def async_step_entity_helper(self, user_input=None):
        """Choose whether helpers populate a newly copied entity."""
        if not self._reference_defaults:
            return await self.async_step_entity_source()

        if (
            user_input is None
            and not self._boiler_calibration_configured
            and CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
            in self._reference_defaults
        ):
            return await self.async_step_boiler_temperature_calibration()

        if user_input is not None:
            try:
                _validate_entity_templates(self.hass, {
                    CONF_PLATFORM: "climate",
                    bc.FORMULA: user_input.get(bc.FORMULA),
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE: user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ),
                })
            except InvalidTemplate as err:
                return self.async_show_form(
                    step_id="entity_helper",
                    data_schema=_helper_usage_schema(user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ), user_input),
                    errors={err.field_name: "invalid_template"},
                )
            if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE in self._reference_defaults:
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._source_entities,
                    self._reference_defaults.get(CONF_PLATFORM),
                    boiler_temperature_calibration_template=(
                        None
                        if user_input.get(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE)
                        == DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                        else user_input.get(
                            CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                        )
                    ),
                    boiler_temperature_calibration_enabled=user_input.get(
                        bc.CALIBRATION_ENABLED,
                        self._reference_defaults.get(bc.CALIBRATION_ENABLED, True),
                    ),
                )
            self._reference_defaults.update(_submitted_boiler_feedback(user_input))
            self._add_use_template_helper = cv.boolean(
                user_input[CONF_USE_TEMPLATE_HELPER],
            )
            self._entity_defaults = (
                dict(self._reference_defaults)
                if self._add_use_template_helper
                else _without_template_helpers(self._reference_defaults)
            )
            self._fan_source_role_choices = (
                _fan_source_role_choices(
                    self.hass,
                    self._source_entities,
                    self._reference_defaults.get(CONF_PLATFORM, ""),
                )
                if self._add_use_template_helper
                else {}
            )
            if self._fan_source_role_choices:
                return await self.async_step_fan_source_roles()
            self._matter_fan_level_sources = (
                _matter_fan_source_level_options(
                    self.hass,
                    self._source_entities,
                    self._reference_defaults.get(CONF_PLATFORM, ""),
                )
                if self._add_use_template_helper
                else {}
            )
            if len(self._matter_fan_level_sources) > 1:
                return await self.async_step_matter_fan_source()
            if self._matter_fan_level_sources:
                self._matter_fan_speed_source, self._matter_fan_levels = next(
                    iter(self._matter_fan_level_sources.items())
                )
                return await self.async_step_matter_fan_control_mode()
            return await self.async_step_entity()

        return self.async_show_form(
            step_id="entity_helper",
            data_schema=_helper_usage_schema(
                self._reference_defaults.get(
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                ),
                self._reference_defaults,
            ),
        )

    async def async_step_boiler_temperature_calibration(self, user_input=None):
        """Select direct or converted setpoints before generating helpers."""
        if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE not in self._reference_defaults:
            return await self.async_step_entity_helper()
        if user_input is not None:
            enabled = cv.boolean(user_input[bc.CALIBRATION_ENABLED])
            self._reference_defaults = _reference_entity_defaults(
                self.hass,
                self._source_entities,
                self._reference_defaults.get(CONF_PLATFORM),
                boiler_temperature_calibration_enabled=enabled,
            )
            self._boiler_calibration_configured = True
            return await self.async_step_entity_helper()
        return self.async_show_form(
            step_id="boiler_temperature_calibration",
            data_schema=_boiler_temperature_calibration_schema(),
        )

    async def async_step_fan_source_roles(self, user_input=None):
        """Assign main, speed, preset, oscillation, and direction fan sources."""
        choices = self._fan_source_role_choices
        if not choices:
            return await self.async_step_entity()
        if user_input is not None:
            roles = {
                role: (
                    ""
                    if user_input.get(field) == FAN_ROLE_NONE
                    else user_input.get(field, "")
                )
                for role, field in FAN_SOURCE_ROLE_FIELDS.items()
            }
            if roles["main"] in choices["main"] and all(
                not roles[role] or roles[role] in choices[role]
                for role in FAN_SOURCE_ROLE_FIELDS
                if role != "main"
            ):
                self._fan_source_roles = roles
                self._entity_defaults = _apply_fan_source_roles(
                    self._entity_defaults or {}, roles
                )
                available_levels = _matter_fan_source_level_options(
                    self.hass, self._source_entities, "fan"
                )
                speed_source = roles.get("speed")
                self._matter_fan_level_sources = (
                    {speed_source: available_levels[speed_source]}
                    if speed_source in available_levels
                    else {}
                )
                return await self.async_step_matter_fan_source()
        return self.async_show_form(
            step_id="fan_source_roles",
            data_schema=_fan_source_role_schema(
                choices,
                _fan_source_role_defaults(self._entity_defaults or {}, choices),
            ),
        )

    async def async_step_matter_fan_source(self, user_input=None):
        """Choose the speed-owning source of a combined virtual fan."""
        if not self._matter_fan_level_sources:
            return await self.async_step_entity()
        if len(self._matter_fan_level_sources) == 1 and user_input is None:
            self._matter_fan_speed_source, self._matter_fan_levels = next(
                iter(self._matter_fan_level_sources.items())
            )
            return await self.async_step_matter_fan_control_mode()
        if user_input is not None:
            source = user_input.get(CONF_MATTER_FAN_SPEED_SOURCE)
            if source in self._matter_fan_level_sources:
                self._matter_fan_speed_source = source
                self._matter_fan_levels = self._matter_fan_level_sources[source]
                return await self.async_step_matter_fan_control_mode()
        return self.async_show_form(
            step_id="matter_fan_source",
            data_schema=_matter_fan_source_schema(self._matter_fan_level_sources),
        )

    async def async_step_matter_fan_levels(self, user_input=None):
        """Choose the source speeds exposed as Matter low, medium and high."""
        if not self._matter_fan_levels or not self._source_entities:
            return await self.async_step_entity()
        errors = _flow_errors(self, "matter_fan_levels")
        if user_input is not None:
            try:
                if not cv.boolean(user_input[CONF_USE_MATTER_FAN_LEVELS]):
                    self._entity_defaults = _apply_matter_fan_percentage_helper(
                        self._entity_defaults or {},
                        self._matter_fan_speed_source or self._source_entities[0],
                    )
                    return await self.async_step_entity()
                selected = tuple(
                    int(user_input[field])
                    for field in (
                        CONF_MATTER_FAN_LOW_LEVEL,
                        CONF_MATTER_FAN_MEDIUM_LEVEL,
                        CONF_MATTER_FAN_HIGH_LEVEL,
                    )
                )
                self._entity_defaults = _apply_matter_fan_level_helper(
                    self._entity_defaults or {},
                    self._matter_fan_speed_source or self._source_entities[0],
                    selected,
                )
                return await self.async_step_entity()
            except (TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_matter_fan_levels"
        return self.async_show_form(
            step_id="matter_fan_levels",
            data_schema=_matter_fan_level_schema(self._matter_fan_levels),
            errors=errors,
        )

    async def async_step_matter_fan_control_mode(self, user_input=None):
        """Choose percentage control or the optional three-level profile."""
        if not self._matter_fan_levels or not self._source_entities:
            return await self.async_step_entity()
        if user_input is not None:
            mode = user_input.get(CONF_MATTER_FAN_CONTROL_MODE)
            if mode == MATTER_FAN_CONTROL_PERCENTAGE:
                self._entity_defaults = _apply_matter_fan_percentage_helper(
                    self._entity_defaults or {},
                    self._matter_fan_speed_source or self._source_entities[0],
                )
                return await self.async_step_entity()
            if mode == MATTER_FAN_CONTROL_THREE_LEVELS:
                return await self.async_step_matter_fan_levels()
        return self.async_show_form(
            step_id="matter_fan_control_mode",
            data_schema=_matter_fan_control_mode_schema(),
        )

    async def async_step_air_quality(self, user_input=None):
        """Configure the Matter aggregate air-quality value separately."""
        return await self._aq_mode_step(user_input)

    @meter_form
    async def async_step_entity(self, user_input=None):
        """Add the first UI-managed virtual entity."""
        if user_input is None and self._tracker_needs_settings(self._entity_defaults):
            return await self._async_tracker_start()
        if user_input is None and self._aq_needs_setup(self._entity_defaults):
            return await self.async_step_air_quality()
        if (
            user_input is None
            and self._motion_hold_configured != tuple(_stored_entity_ids(
                (self._entity_defaults or {}).get(CONF_SOURCE_ENTITIES_TEXT)
            ))
            and self._entity_defaults is not None
            and _is_automatic_motion_helper(self._entity_defaults)
        ):
            return await self.async_step_motion_hold()
        errors = _flow_errors(self, "entity")
        if user_input is not None:
            user_input = _flatten_entity_form_sections(user_input)
            user_input = _align_form_entity_id_domain(user_input)
            user_input = _merge_entity_form_defaults(
                user_input,
                self._entity_defaults,
            )
            user_input = _refresh_generated_entity_id(user_input, self._entity_defaults)
            try:
                user_input, self._reference_defaults = _refresh_add_reference_defaults(
                    self.hass,
                    user_input,
                    self._reference_defaults,
                    use_template_helper=self._add_use_template_helper,
                )
            except InvalidEntityReference as err:
                errors[err.field_name] = "invalid_entity_id"
        if user_input is not None and not errors and self._aq_needs_setup(user_input):
            self._entity_defaults = _complete_domain_form_defaults(user_input)
            return await self.async_step_air_quality()
        if (
            user_input is not None
            and not errors
            and _needs_domain_specific_form(user_input)
        ):
            user_input = _complete_domain_form_defaults(user_input)
            self._entity_defaults = user_input
            if self._tracker_needs_settings(user_input):
                return await self._async_tracker_start(edit=getattr(self, "_edit_index", None) is not None)
            return self.async_show_form(
                step_id="entity",
                data_schema=_entity_schema(user_input, hass=self.hass, include_tracking=False),
            )
        if user_input is not None and not errors:
            user_input = _with_hidden_native_template_defaults(
                user_input,
                self._entity_defaults,
            )
            try:
                device_name, entity = await _async_build_entity_config(
                    self.hass, user_input
                )
                _set_auto_helper_profile(
                    entity,
                    user_input,
                    (self._reference_defaults if self._add_use_template_helper else {}),
                )
                device_config = _build_device_config(user_input, device_name, self.hass)
                options = _append_ui_entity(
                    {ATTR_DEVICES: {}, ATTR_DEVICE_ATTRIBUTES: {}},
                    device_name,
                    entity,
                    device_config,
                )
                return self.async_create_entry(
                    title=self._pending_title,
                    data=self._pending_data,
                    options=options,
                )
            except InvalidJson as err:
                errors[err.field_name] = "invalid_json"
            except InvalidTemplate as err:
                errors[err.field_name] = "invalid_template"
            except InvalidEntityReference as err:
                errors[err.field_name] = "invalid_entity_id"
            except InvalidEntityId:
                errors[ATTR_ENTITY_ID] = "invalid_entity_id"
            except EntityIdAlreadyUsed:
                errors[ATTR_ENTITY_ID] = "entity_id_used"
            except InvalidDomainOptions:
                errors[_domain_options_error_field(user_input)] = (
                    "invalid_domain_options"
                )
            except InvalidFieldValue as err:
                errors[err.field_name] = err.error_code
            except InvalidConfigurationUrl:
                errors[CONF_DEVICE_CONFIGURATION_URL] = "invalid_configuration_url"
            except MissingDeviceName:
                errors[CONF_DEVICE_NAME] = "required"
            except MissingEntityName:
                errors[CONF_ENTITY_NAME] = "required"

        if user_input is not None:
            self._entity_defaults = user_input
        return self.async_show_form(
            step_id="entity",
            data_schema=_entity_schema(user_input or self._entity_defaults, hass=self.hass, include_tracking=False),
            errors=errors,
        )

    async def async_step_motion_hold(self, user_input=None):
        """Choose how long this generated motion helper remains detected."""
        errors = _flow_errors(self, "motion_hold")
        if user_input is not None:
            try:
                self._entity_defaults = _apply_motion_hold_minutes(
                    self._entity_defaults or {},
                    user_input[CONF_MOTION_HOLD_MINUTES],
                    user_input[CONF_MOTION_DETECTION_LOGIC],
                )
                self._motion_hold_configured = tuple(_stored_entity_ids(
                    self._entity_defaults.get(CONF_SOURCE_ENTITIES_TEXT)
                ))
                return await self.async_step_entity()
            except (InvalidDomainOptions, KeyError):
                errors[CONF_MOTION_HOLD_MINUTES] = "invalid_domain_options"
        return self.async_show_form(
            step_id="motion_hold",
            data_schema=_motion_hold_schema(self._entity_defaults or {}),
            errors=errors,
        )

    async def async_step_import(self, import_data):
        """Reject non-UI import. Virtual Layer is UI-only."""
        return self.async_abort(reason="import_not_supported")


@_log_unhandled_flow_errors
class VirtualOptionsFlowHandler(MeterFlow, FusionFlow, PatrolFlow, _CopyDeviceFlow, _TrackerSettingsFlow, _AirQualityLogicFlow, config_entries.OptionsFlow):
    """Virtual Layer options flow."""

    def __init__(self) -> None:
        self._edit_device_name: str | None = None
        self._edit_index: int | None = None
        self._edit_selection_key: str | None = None
        self._edit_entity_snapshot: dict[str, Any] | None = None
        self._managed_device_name: str | None = None
        self._entity_defaults: dict[str, Any] | None = None
        self._reference_defaults: dict[str, Any] = {}
        self._add_target_device_name: str | None = None
        self._add_source_entities: list[str] = []
        self._add_use_template_helper = True
        self._add_boiler_calibration_configured = False
        self._copy_auto_helper_profile: dict[str, Any] | None = None
        self._add_matter_fan_levels: tuple[int, ...] = ()
        self._add_matter_fan_level_sources: dict[str, tuple[int, ...]] = {}
        self._add_matter_fan_speed_source: str | None = None
        self._add_fan_source_role_choices: dict[str, tuple[str, ...]] = {}
        self._add_fan_source_roles: dict[str, str] = {}
        self._edit_auto_helper_profile: dict[str, Any] | None = None
        self._edit_current_defaults: dict[str, Any] | None = None
        self._edit_original_platform: str | None = None
        self._edit_target_device_name: str | None = None
        self._edit_target_platform: str | None = None
        self._edit_source_entities: list[str] | None = None
        self._edit_helper_update_mode: str | None = None
        self._edit_cross_domain_conversion = False
        self._edit_platform_changed = False
        self._edit_sources_changed = False
        self._edit_matter_fan_levels: tuple[int, ...] = ()
        self._edit_matter_fan_level_sources: dict[str, tuple[int, ...]] = {}
        self._edit_matter_fan_speed_source: str | None = None
        self._edit_fan_source_role_choices: dict[str, tuple[str, ...]] = {}
        self._edit_fan_source_roles: dict[str, str] = {}
        self._add_motion_hold_configured = False
        self._edit_motion_hold_configured = False

    async def async_step_init(self, user_input=None):
        await async_get_catalog(self.hass)
        if self.config_entry.data.get("geojson_group"):
            return await self.async_step_geojson(user_input)
        if self.config_entry.data.get("presence_fusion"):
            return await self.async_step_fusion(user_input)
        errors = _flow_errors(self, "init")
        if user_input is not None:
            if user_input[CONF_ACTION] == "manage_geojson":
                self._geo_return = "init"
                return await self.async_step_geojson()
            if user_input[CONF_ACTION] == "camera_patrol":
                return await self.async_step_patrol_camera()
            if user_input[CONF_ACTION] == ACTION_COPY_DEVICE:
                return await self.async_step_copy_device()
            if user_input[CONF_ACTION] == ACTION_FINISH:
                return self.async_create_entry(
                    data=_plain_options(self.config_entry.options)
                )
            if user_input[CONF_ACTION] == ACTION_EDIT_ENTITY:
                return await self.async_step_select_entity()
            if user_input[CONF_ACTION] == "move_entities":
                return await self.async_step_move_entities()
            if user_input[CONF_ACTION] == ACTION_COPY_ENTITY:
                return await self.async_step_copy_entity()
            if user_input[CONF_ACTION] == ACTION_DELETE_ENTITY:
                return await self.async_step_delete_entities()
            if user_input[CONF_ACTION] == ACTION_REGENERATE_ENTITY_IDS:
                return await self.async_step_regenerate_entity_ids()
            if user_input[CONF_ACTION] == ACTION_MANAGE_DEVICES:
                return await self.async_step_select_device()
            if user_input[CONF_ACTION] == ACTION_DELETE_DEVICE:
                return await self.async_step_delete_device()
            return await self.async_step_entity_source()

        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(self.config_entry.options),
            errors=errors,
        )

    async def async_step_regenerate_entity_ids(self, user_input=None):
        """Regenerate all valid virtual entity IDs after explicit confirmation."""
        if not _entity_choices(self.config_entry.options):
            return await self.async_step_init()
        if user_input is not None:
            if user_input.get(CONF_CONFIRM_REGENERATE_ENTITY_IDS) is True:
                return self.async_create_entry(
                    data=_regenerate_ui_entity_ids(self.hass, self.config_entry.options)
                )
            return self.async_show_form(
                step_id="regenerate_entity_ids",
                data_schema=_regenerate_entity_ids_schema(),
                errors={CONF_CONFIRM_REGENERATE_ENTITY_IDS: "required"},
            )
        return self.async_show_form(
            step_id="regenerate_entity_ids",
            data_schema=_regenerate_entity_ids_schema(),
        )

    async def async_step_select_device(self, user_input=None):
        """Select a logical Device without exposing entity-specific settings."""
        errors = _flow_errors(self, "select_device")
        if not _managed_device_choices(self.config_entry.options):
            return self.async_show_form(
                step_id="init",
                data_schema=_options_schema(self.config_entry.options),
                errors=_flow_errors(self, "init", {"base": "no_devices"}),
            )

        if user_input is not None:
            device_name = user_input.get(CONF_MANAGED_DEVICE_NAME)
            if device_name in _managed_device_choices(self.config_entry.options):
                self._managed_device_name = device_name
                return await self.async_step_edit_device()
            errors[CONF_MANAGED_DEVICE_NAME] = "device_not_found"

        return self.async_show_form(
            step_id="select_device",
            data_schema=_select_device_schema(self.config_entry.options),
            errors=errors,
        )

    async def async_step_edit_device(self, user_input=None):
        """Edit Device metadata independently from its virtual entities."""
        if self._managed_device_name is None:
            return await self.async_step_select_device()
        if self._managed_device_name not in _options_devices(self.config_entry.options):
            return await self.async_step_select_device()

        errors = _flow_errors(self, "edit_device")
        snapshot = _get_device_attributes(self.config_entry.options, self._managed_device_name)
        if user_input is not None and snapshot != getattr(self, "_device_metadata_snapshot", snapshot):
            errors["base"] = "device_changed"
            user_input = None
        self._device_metadata_snapshot = _plain_options(snapshot)
        if user_input is not None:
            try:
                new_device_name = _make_device_name(
                    user_input[CONF_DEVICE_NAME],
                ).strip()
                device_config = _build_device_config(
                    user_input, new_device_name, self.hass, config_entry_id=self.config_entry.entry_id
                )
                options = _replace_ui_device(
                    self.config_entry.options,
                    self._managed_device_name,
                    new_device_name,
                    device_config,
                    self.hass,
                )
                return self.async_create_entry(data=options)
            except InvalidFieldValue as err:
                errors[err.field_name] = err.error_code
            except InvalidConfigurationUrl:
                errors[CONF_DEVICE_CONFIGURATION_URL] = "invalid_configuration_url"
            except MissingDeviceName:
                errors[CONF_DEVICE_NAME] = "required"
            except InvalidEntitySelection:
                errors["base"] = "device_not_found"

        defaults = user_input or _device_form_defaults(
            self.config_entry.options,
            self._managed_device_name,
        )
        return self.async_show_form(
            step_id="edit_device",
            data_schema=_device_schema(defaults),
            errors=errors,
        )

    async def async_step_entity_source(self, user_input=None):
        """Choose an existing entity to prefill a new virtual entity."""
        errors = _flow_errors(self, "entity_source")
        if user_input is not None:
            self._add_boiler_calibration_configured = False
            try:
                preset = _tracker_creation_defaults(user_input)
                if preset is not None:
                    self._reference_defaults = {}
                    self._add_source_entities = _stored_entity_ids(preset.get(CONF_SOURCE_ENTITIES_TEXT))
                    self._add_target_device_name = user_input.get(CONF_TARGET_DEVICE_NAME)
                    self._entity_defaults = _with_existing_device_defaults(
                        preset, self.config_entry.options, self._add_target_device_name, self.hass,
                        config_entry_id=self.config_entry.entry_id,
                    )
                    return await self.async_step_entity()
                self._add_source_entities = _normalize_reference_entity_ids(
                    user_input.get(CONF_REFERENCE_ENTITY_ID),
                )
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._add_source_entities,
                )
                self._add_target_device_name = user_input.get(
                    CONF_TARGET_DEVICE_NAME,
                )
                if self._reference_defaults:
                    if (
                        len(self._add_source_entities) > 1
                        and self._reference_defaults[CONF_PLATFORM] == "sensor"
                        and _sensor_conversion_choices(self._add_source_entities)
                    ):
                        if not _sensor_conversion_choices(
                            self._add_source_entities, self.hass
                        ):
                            if _sensor_state_sources_support_numeric_conversion(
                                self._add_source_entities, self.hass
                            ):
                                errors["base"] = "incompatible_sensor_sources"
                            else:
                                return await self.async_step_entity_helper()
                        else:
                            return await self.async_step_sensor_conversion()
                        return self.async_show_form(
                            step_id="entity_source",
                            data_schema=_reference_entity_schema(creation=True,
                                device_options=_existing_device_options(
                                    self.hass, self.config_entry.options
                                ),
                            ),
                            errors=errors,
                        )
                    if len(self._add_source_entities) == 1 or _has_entity_type_choice(
                        self._add_source_entities,
                        self._reference_defaults[CONF_PLATFORM],
                    ):
                        return await self.async_step_entity_type()
                    return await self.async_step_entity_helper()
                self._entity_defaults = _with_existing_device_defaults(
                    {},
                    self.config_entry.options,
                    self._add_target_device_name,
                    self.hass,
                    config_entry_id=self.config_entry.entry_id,
                )
                return await self.async_step_entity()
            except (
                InvalidEntityReference,
                KeyError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
                vol.Invalid,
            ) as err:
                _LOGGER.exception(
                    "Unable to build defaults for selected source entities "
                    "(flow=%s, step=entity_source): %s",
                    type(self).__name__,
                    err,
                )
                errors[CONF_REFERENCE_ENTITY_ID] = "invalid_entity_id"

        return self.async_show_form(
            step_id="entity_source",
            data_schema=_reference_entity_schema(creation=True,
                creation_kind=(user_input or {}).get("tracker_creation", "standard"),
                entity_ids=_stored_entity_ids((user_input or {}).get(CONF_REFERENCE_ENTITY_ID)),
                default_device_name=(user_input or {}).get(CONF_TARGET_DEVICE_NAME),
                device_options=_existing_device_options(
                    self.hass, self.config_entry.options
                ),
            ),
            errors=errors,
        )

    async def async_step_entity_type(self, user_input=None):
        """Choose the virtual entity domain for selected sources."""
        if not self._add_source_entities or not self._reference_defaults:
            return await self.async_step_entity_source()

        errors = _flow_errors(self, "entity_type")
        inferred_platform = self._reference_defaults[CONF_PLATFORM]
        if user_input is not None:
            try:
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._add_source_entities,
                    user_input[CONF_TARGET_ENTITY_TYPE],
                )
                if self._reference_defaults[
                    CONF_PLATFORM
                ] == "sensor" and _sensor_conversion_choices(self._add_source_entities):
                    choices = _sensor_conversion_choices(
                        self._add_source_entities, self.hass
                    )
                    if not choices:
                        if not _sensor_state_sources_support_numeric_conversion(
                            self._add_source_entities, self.hass
                        ) and all(e.startswith("sensor.") for e in self._add_source_entities):
                            return await self.async_step_entity_helper()
                        errors["base"] = "incompatible_sensor_sources"
                    else:
                        return await self.async_step_sensor_conversion()
                    return self.async_show_form(
                        step_id="entity_type",
                        data_schema=_entity_type_schema(
                            self._add_source_entities, inferred_platform
                        ),
                        errors=errors,
                    )
                return await self.async_step_entity_helper()
            except InvalidEntityReference:
                errors["base"] = "source_unavailable"

        return self.async_show_form(
            step_id="entity_type",
            data_schema=_entity_type_schema(
                self._add_source_entities,
                inferred_platform,
            ),
            errors=errors,
        )

    async def async_step_sensor_conversion(self, user_input=None):
        """Choose a typed control-domain value for a newly added sensor."""
        choices = _sensor_conversion_choices(self._add_source_entities, self.hass)
        if not choices:
            return await self.async_step_entity_source()
        errors = _flow_errors(self, "sensor_conversion")
        if user_input is not None:
            choice = _selected_sensor_conversion_choice(
                self._add_source_entities, self.hass, user_input, choices
            )
            if choice is not None:
                self._reference_defaults = _apply_sensor_conversion_defaults(
                    self.hass,
                    self._reference_defaults,
                    choice,
                    user_input.get(
                        CONF_SENSOR_AGGREGATION,
                        SENSOR_AGGREGATION_AVERAGE,
                    ),
                )
                return await self.async_step_entity_helper()
            errors["base"] = "incompatible_sensor_sources"
        return self.async_show_form(
            step_id="sensor_conversion",
            data_schema=_sensor_conversion_schema(choices, submitted=user_input),
            errors=errors,
        )

    async def async_step_entity_helper(self, user_input=None):
        """Choose whether helpers populate a newly copied entity."""
        if not self._reference_defaults:
            return await self.async_step_entity_source()

        if (
            user_input is None
            and not self._add_boiler_calibration_configured
            and CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
            in self._reference_defaults
        ):
            return await self.async_step_boiler_temperature_calibration()

        if user_input is not None:
            try:
                _validate_entity_templates(self.hass, {
                    CONF_PLATFORM: "climate",
                    bc.FORMULA: user_input.get(bc.FORMULA),
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE: user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ),
                })
            except InvalidTemplate as err:
                return self.async_show_form(
                    step_id="entity_helper",
                    data_schema=_helper_usage_schema(user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ), user_input),
                    errors={err.field_name: "invalid_template"},
                )
            if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE in self._reference_defaults:
                self._reference_defaults = _reference_entity_defaults(
                    self.hass,
                    self._add_source_entities,
                    self._reference_defaults.get(CONF_PLATFORM),
                    boiler_temperature_calibration_template=(
                        None
                        if user_input.get(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE)
                        == DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                        else user_input.get(
                            CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                        )
                    ),
                    boiler_temperature_calibration_enabled=user_input.get(
                        bc.CALIBRATION_ENABLED,
                        self._reference_defaults.get(bc.CALIBRATION_ENABLED, True),
                    ),
                )
            self._reference_defaults.update(_submitted_boiler_feedback(user_input))
            self._add_use_template_helper = cv.boolean(
                user_input[CONF_USE_TEMPLATE_HELPER],
            )
            defaults = (
                dict(self._reference_defaults)
                if self._add_use_template_helper
                else _without_template_helpers(self._reference_defaults)
            )
            self._entity_defaults = _with_existing_device_defaults(
                defaults,
                self.config_entry.options,
                self._add_target_device_name,
                self.hass,
                config_entry_id=self.config_entry.entry_id,
            )
            self._add_fan_source_role_choices = (
                _fan_source_role_choices(
                    self.hass,
                    self._add_source_entities,
                    self._reference_defaults.get(CONF_PLATFORM, ""),
                )
                if self._add_use_template_helper
                else {}
            )
            if self._add_fan_source_role_choices:
                return await self.async_step_fan_source_roles()
            self._add_matter_fan_level_sources = (
                _matter_fan_source_level_options(
                    self.hass,
                    self._add_source_entities,
                    self._reference_defaults.get(CONF_PLATFORM, ""),
                )
                if self._add_use_template_helper
                else {}
            )
            if len(self._add_matter_fan_level_sources) > 1:
                return await self.async_step_matter_fan_source()
            if self._add_matter_fan_level_sources:
                self._add_matter_fan_speed_source, self._add_matter_fan_levels = next(
                    iter(self._add_matter_fan_level_sources.items())
                )
                return await self.async_step_matter_fan_control_mode()
            return await self.async_step_entity()

        return self.async_show_form(
            step_id="entity_helper",
            data_schema=_helper_usage_schema(
                self._reference_defaults.get(
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                ),
                self._reference_defaults,
            ),
        )

    async def async_step_boiler_temperature_calibration(self, user_input=None):
        """Select direct or converted setpoints before generating helpers."""
        if CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE not in self._reference_defaults:
            return await self.async_step_entity_helper()
        if user_input is not None:
            enabled = cv.boolean(user_input[bc.CALIBRATION_ENABLED])
            self._reference_defaults = _reference_entity_defaults(
                self.hass,
                self._add_source_entities,
                self._reference_defaults.get(CONF_PLATFORM),
                boiler_temperature_calibration_enabled=enabled,
            )
            self._add_boiler_calibration_configured = True
            return await self.async_step_entity_helper()
        return self.async_show_form(
            step_id="boiler_temperature_calibration",
            data_schema=_boiler_temperature_calibration_schema(),
        )

    async def async_step_fan_source_roles(self, user_input=None):
        """Assign the source responsible for each added or edited fan role."""
        choices = (
            self._edit_fan_source_role_choices
            if self._edit_fan_source_role_choices
            else self._add_fan_source_role_choices
        )
        if not choices:
            return await self.async_step_matter_fan_source()
        if user_input is not None:
            roles = {
                role: (
                    ""
                    if user_input.get(field) == FAN_ROLE_NONE
                    else user_input.get(field, "")
                )
                for role, field in FAN_SOURCE_ROLE_FIELDS.items()
            }
            if roles["main"] in choices["main"] and all(
                not roles[role] or roles[role] in choices[role]
                for role in FAN_SOURCE_ROLE_FIELDS
                if role != "main"
            ):
                self._entity_defaults = _apply_fan_source_roles(
                    self._entity_defaults or {}, roles
                )
                if self._edit_fan_source_role_choices:
                    self._edit_fan_source_roles = roles
                    available_levels = _matter_fan_source_level_options(
                        self.hass, self._edit_source_entities or (), "fan"
                    )
                    speed_source = roles.get("speed")
                    self._edit_matter_fan_level_sources = (
                        {speed_source: available_levels[speed_source]}
                        if speed_source in available_levels
                        else {}
                    )
                else:
                    self._add_fan_source_roles = roles
                    available_levels = _matter_fan_source_level_options(
                        self.hass, self._add_source_entities, "fan"
                    )
                    speed_source = roles.get("speed")
                    self._add_matter_fan_level_sources = (
                        {speed_source: available_levels[speed_source]}
                        if speed_source in available_levels
                        else {}
                    )
                return await self.async_step_matter_fan_source()
        return self.async_show_form(
            step_id="fan_source_roles",
            data_schema=_fan_source_role_schema(
                choices,
                _fan_source_role_defaults(self._entity_defaults or {}, choices),
            ),
        )

    async def async_step_matter_fan_source(self, user_input=None):
        """Choose the speed-owning source for an added or edited fan."""
        source_options = (
            self._edit_matter_fan_level_sources
            if self._edit_matter_fan_level_sources
            else self._add_matter_fan_level_sources
        )
        if not source_options:
            return (
                await self.async_step_edit_entity()
                if self._edit_source_entities is not None
                else await self.async_step_entity()
            )
        if len(source_options) == 1 and user_input is None:
            source, levels = next(iter(source_options.items()))
            if self._edit_matter_fan_level_sources:
                self._edit_matter_fan_speed_source = source
                self._edit_matter_fan_levels = levels
            else:
                self._add_matter_fan_speed_source = source
                self._add_matter_fan_levels = levels
            return await self.async_step_matter_fan_control_mode()
        if user_input is not None:
            source = user_input.get(CONF_MATTER_FAN_SPEED_SOURCE)
            if source in source_options:
                if self._edit_matter_fan_level_sources:
                    self._edit_matter_fan_speed_source = source
                    self._edit_matter_fan_levels = source_options[source]
                else:
                    self._add_matter_fan_speed_source = source
                    self._add_matter_fan_levels = source_options[source]
                return await self.async_step_matter_fan_control_mode()
        return self.async_show_form(
            step_id="matter_fan_source",
            data_schema=_matter_fan_source_schema(source_options),
        )

    async def async_step_add_matter_fan_levels(self, user_input=None):
        """Choose Matter's three exposed speeds for an added stepped fan."""
        if not self._add_matter_fan_levels or not self._add_source_entities:
            return await self.async_step_entity()
        errors = _flow_errors(self, "matter_fan_levels")
        if user_input is not None:
            try:
                if not cv.boolean(user_input[CONF_USE_MATTER_FAN_LEVELS]):
                    return await self.async_step_entity()
                selected = tuple(
                    int(user_input[field])
                    for field in (
                        CONF_MATTER_FAN_LOW_LEVEL,
                        CONF_MATTER_FAN_MEDIUM_LEVEL,
                        CONF_MATTER_FAN_HIGH_LEVEL,
                    )
                )
                self._entity_defaults = _apply_matter_fan_level_helper(
                    self._entity_defaults or {},
                    self._add_matter_fan_speed_source or self._add_source_entities[0],
                    selected,
                )
                return await self.async_step_entity()
            except (TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_matter_fan_levels"
        return self.async_show_form(
            step_id="matter_fan_levels",
            data_schema=_matter_fan_level_schema(self._add_matter_fan_levels),
            errors=errors,
        )

    async def async_step_air_quality(self, user_input=None):
        """Configure Matter aggregate air quality for a new entity."""
        return await self._aq_mode_step(user_input)

    @meter_form
    async def async_step_entity(self, user_input=None):
        """Add a UI-managed virtual entity."""
        if user_input is None and self._tracker_needs_settings(self._entity_defaults):
            return await self._async_tracker_start()
        if user_input is None and self._aq_needs_setup(self._entity_defaults):
            return await self.async_step_air_quality()
        if (
            user_input is None
            and self._add_motion_hold_configured != tuple(_stored_entity_ids(
                (self._entity_defaults or {}).get(CONF_SOURCE_ENTITIES_TEXT)
            ))
            and self._entity_defaults is not None
            and _is_automatic_motion_helper(self._entity_defaults)
        ):
            return await self.async_step_motion_hold()
        errors = _flow_errors(self, "entity")
        if user_input is not None:
            user_input = _flatten_entity_form_sections(user_input)
            user_input = _align_form_entity_id_domain(user_input)
            user_input = _merge_entity_form_defaults(
                user_input,
                self._entity_defaults,
            )
            user_input = _refresh_generated_entity_id(user_input, self._entity_defaults)
            try:
                user_input, self._reference_defaults = _refresh_add_reference_defaults(
                    self.hass,
                    user_input,
                    self._reference_defaults,
                    use_template_helper=self._add_use_template_helper,
                )
            except InvalidEntityReference as err:
                errors[err.field_name] = "invalid_entity_id"
        if user_input is not None and not errors and self._aq_needs_setup(user_input):
            self._entity_defaults = _complete_domain_form_defaults(user_input)
            return await self.async_step_air_quality()
        if (
            user_input is not None
            and not errors
            and _needs_domain_specific_form(user_input)
        ):
            user_input = _complete_domain_form_defaults(user_input)
            self._entity_defaults = user_input
            if self._tracker_needs_settings(user_input):
                return await self._async_tracker_start(edit=getattr(self, "_edit_index", None) is not None)
            return self.async_show_form(
                step_id="entity",
                data_schema=_entity_schema(user_input, hass=self.hass, include_tracking=False),
            )
        if user_input is not None and not errors:
            user_input = _with_hidden_native_template_defaults(
                user_input,
                self._entity_defaults,
            )
            try:
                device_name, entity = await _async_build_entity_config(
                    self.hass, user_input
                )
                _set_auto_helper_profile(
                    entity,
                    user_input,
                    (self._reference_defaults if self._add_use_template_helper else {}),
                )
                if self._copy_auto_helper_profile is not None:
                    entity[CONF_AUTO_HELPER] = copy.deepcopy(
                        self._copy_auto_helper_profile
                    )
                device_config = _build_device_config(
                    user_input, device_name, self.hass, config_entry_id=self.config_entry.entry_id
                )
                options = _append_ui_entity(
                    self.config_entry.options,
                    device_name,
                    entity,
                    device_config,
                )
                return self.async_create_entry(data=options)
            except InvalidJson as err:
                errors[err.field_name] = "invalid_json"
            except InvalidTemplate as err:
                errors[err.field_name] = "invalid_template"
            except InvalidEntityReference as err:
                errors[err.field_name] = "invalid_entity_id"
            except InvalidEntityId:
                errors[ATTR_ENTITY_ID] = "invalid_entity_id"
            except EntityIdAlreadyUsed:
                errors[ATTR_ENTITY_ID] = "entity_id_used"
            except InvalidDomainOptions:
                errors[_domain_options_error_field(user_input)] = (
                    "invalid_domain_options"
                )
            except InvalidFieldValue as err:
                errors[err.field_name] = err.error_code
            except InvalidConfigurationUrl:
                errors[CONF_DEVICE_CONFIGURATION_URL] = "invalid_configuration_url"
            except MissingDeviceName:
                errors[CONF_DEVICE_NAME] = "required"
            except MissingEntityName:
                errors[CONF_ENTITY_NAME] = "required"

        if user_input is not None:
            self._entity_defaults = user_input
        return self.async_show_form(
            step_id="entity",
            data_schema=_entity_schema(user_input or self._entity_defaults, hass=self.hass, include_tracking=False),
            errors=errors,
        )

    async def async_step_motion_hold(self, user_input=None):
        """Choose the hold time for a newly added motion helper."""
        errors = _flow_errors(self, "motion_hold")
        if user_input is not None:
            try:
                self._entity_defaults = _apply_motion_hold_minutes(
                    self._entity_defaults or {},
                    user_input[CONF_MOTION_HOLD_MINUTES],
                    user_input[CONF_MOTION_DETECTION_LOGIC],
                )
                self._add_motion_hold_configured = tuple(_stored_entity_ids(
                    self._entity_defaults.get(CONF_SOURCE_ENTITIES_TEXT)
                ))
                return await self.async_step_entity()
            except (InvalidDomainOptions, KeyError):
                errors[CONF_MOTION_HOLD_MINUTES] = "invalid_domain_options"
        return self.async_show_form(
            step_id="motion_hold",
            data_schema=_motion_hold_schema(self._entity_defaults or {}),
            errors=errors,
        )

    def _selection_changed(self, step, user_input, choices):
        """Bind positional choices to the records actually displayed."""
        devices = _options_devices(self.config_entry.options)
        # Stable-key choices ("key", ...) must be snapshotted too; index them
        # once instead of scanning every Device per choice.
        stable = {}
        for device_name, entities in devices.items():
            for index, entity in enumerate(_entity_list_or_empty(entities)):
                if isinstance(entity, Mapping) and isinstance(entity.get(ATTR_ENTITY_KEY), str):
                    stable.setdefault(entity[ATTR_ENTITY_KEY], []).append((device_name, index))
        current = {}
        for key in choices:
            try:
                parsed = json.loads(key)
                if (isinstance(parsed, list) and len(parsed) == 2 and parsed[0] == "key"
                        and isinstance(parsed[1], str)):
                    locations = stable.get(parsed[1], [])
                    if len(locations) != 1:
                        continue
                    device, index = locations[0]
                else:
                    device, index = _parse_entity_key(key)
                current[key] = _plain_options(devices[device][index])
            except (InvalidEntitySelection, KeyError, IndexError, TypeError, ValueError):
                continue
        snapshots = getattr(self, "_selection_snapshots", {})
        previous = snapshots.get(step, current)
        selected = (user_input or {}).get(CONF_ENTITY_KEYS, [])
        if user_input and CONF_ENTITY_KEY in user_input:
            selected = [user_input[CONF_ENTITY_KEY]]
        changed = any(key in previous and (key not in current or previous[key] != current[key]) for key in selected)
        snapshots[step] = current
        self._selection_snapshots = snapshots
        return changed

    async def async_step_move_entities(self, user_input=None):
        """Move stored records without changing their identities."""
        choices = _entity_choices(self.config_entry.options)
        errors = {}
        if self._selection_changed("move_entities", user_input, choices):
            errors["base"] = "entity_changed"
        elif user_input is not None:
            try:
                target = _make_device_name(user_input.get(CONF_DEVICE_NAME, "")).strip()
                if not target:
                    raise MissingDeviceName
                options = _plain_options(self.config_entry.options)
                devices = options[ATTR_DEVICES]
                lookup = _entity_selection_lookup(options)
                positions = {lookup[key] for key in user_input.get(CONF_ENTITY_KEYS, [])}
                if not positions:
                    raise InvalidEntitySelection
                moved = []
                for device, index in sorted(positions, reverse=True):
                    moved.append(devices[device].pop(index))
                devices.setdefault(target, []).extend(reversed(moved))
                return self.async_create_entry(data=options)
            except MissingDeviceName:
                errors[CONF_DEVICE_NAME] = "required"
            except (InvalidEntitySelection, KeyError, IndexError):
                errors["base"] = "entity_not_found"
        schema = dict(_delete_entities_schema(self.config_entry.options, choices).schema)
        schema[vol.Required(CONF_DEVICE_NAME)] = selector.SelectSelector(selector.SelectSelectorConfig(
            options=list(_options_devices(self.config_entry.options)), custom_value=True,
            mode=selector.SelectSelectorMode.DROPDOWN, sort=True,
        ))
        return self.async_show_form(step_id="move_entities", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_select_entity(self, user_input=None):
        """Select a UI-managed virtual entity to edit."""
        errors = _flow_errors(self, "select_entity")
        choices = _entity_choices(self.config_entry.options)
        if self._selection_changed("select_entity", user_input, choices):
            errors["base"] = "entity_changed"
            user_input = None
        if not choices and not errors:
            return self.async_show_form(
                step_id="init",
                data_schema=_options_schema(self.config_entry.options),
                errors=_flow_errors(self, "init", {"base": "no_entities"}),
            )

        if user_input is not None:
            try:
                device_name, index = _find_entity_by_selection_key(
                    self.config_entry.options,
                    user_input[CONF_ENTITY_KEY],
                )
                entity = _get_ui_entity(self.config_entry.options, device_name, index)
                self._edit_selection_key = user_input[CONF_ENTITY_KEY]
                self._formaldehyde_unit_recommendation_seen = False
                self._edit_entity_snapshot = _plain_options(entity)
                self._edit_device_name = device_name
                self._edit_index = index
                return await self.async_step_edit_entity_source()
            except InvalidEntitySelection:
                errors[CONF_ENTITY_KEY] = "entity_not_found"

        return self.async_show_form(
            step_id="select_entity",
            data_schema=_select_entity_schema(self.config_entry.options, choices),
            errors=errors,
        )

    async def async_step_copy_entity(self, user_input=None):
        """Copy a virtual entity into a new editable entity on the same Device."""
        errors = _flow_errors(self, "copy_entity")
        choices = _entity_choices(self.config_entry.options)
        if self._selection_changed("copy_entity", user_input, choices):
            errors["base"] = "entity_changed"
            user_input = None
        if not choices and not errors:
            return await self.async_step_init()

        if user_input is not None:
            try:
                device_name, index = _find_entity_by_selection_key(
                    self.config_entry.options, user_input[CONF_ENTITY_KEY]
                )
                entity = _get_ui_entity(self.config_entry.options, device_name, index)
                defaults = _entity_form_defaults(
                    device_name, entity, self.config_entry.options
                )
                original_name = defaults[CONF_ENTITY_NAME]
                language = self.hass.config.language.partition("-")[0].lower()
                suffix = _COPY_ENTITY_NAME_SUFFIXES.get(language, "Copy")
                defaults[CONF_ENTITY_NAME] = f"{original_name} {suffix}"
                defaults[ATTR_ENTITY_ID] = _copied_entity_id(
                    self.hass, entity, defaults[CONF_ENTITY_NAME]
                )
                self._entity_defaults = _complete_domain_form_defaults(defaults)
                self._reference_defaults = {}
                profile = _plain_options(entity.get(CONF_AUTO_HELPER))
                self._copy_auto_helper_profile = (
                    profile if isinstance(profile, dict) else None
                )
                self._add_source_entities = _stored_entity_ids(
                    defaults.get(CONF_SOURCE_ENTITIES_TEXT)
                )
                # A copy preserves its configured templates verbatim instead
                # of regenerating them from sources while it is first saved.
                self._add_use_template_helper = False
                self._add_motion_hold_configured = tuple(self._add_source_entities)
                return await self.async_step_entity()
            except InvalidEntitySelection:
                errors[CONF_ENTITY_KEY] = "entity_not_found"

        return self.async_show_form(
            step_id="copy_entity",
            data_schema=_select_entity_schema(self.config_entry.options, choices),
            errors=errors,
        )

    async def async_step_delete_entities(self, user_input=None):
        """Delete one or more UI-managed virtual entities."""
        errors = _flow_errors(self, "delete_entities")
        choices = _entity_choices(self.config_entry.options, include_invalid=True)
        if self._selection_changed("delete_entities", user_input, choices):
            errors["base"] = "entity_changed"
            user_input = None
        if not choices and not errors:
            return self.async_show_form(
                step_id="init",
                data_schema=_options_schema(self.config_entry.options),
                errors=_flow_errors(self, "init", {"base": "no_entities"}),
            )

        if user_input is not None:
            try:
                options = _delete_ui_entities(
                    self.config_entry.options,
                    user_input.get(CONF_ENTITY_KEYS, []),
                )
                return self.async_create_entry(data=options)
            except InvalidEntitySelection:
                errors[CONF_ENTITY_KEYS] = "entity_not_found"

        return self.async_show_form(
            step_id="delete_entities",
            data_schema=_delete_entities_schema(self.config_entry.options, choices),
            errors=errors,
        )

    async def async_step_delete_device(self, user_input=None):
        """Delete a Device, including malformed groups that cannot be edited."""
        errors = _flow_errors(self, "delete_device")
        if not _managed_device_choices(self.config_entry.options):
            return self.async_show_form(
                step_id="init",
                data_schema=_options_schema(self.config_entry.options),
                errors=_flow_errors(self, "init", {"base": "no_devices"}),
            )

        if user_input is not None:
            try:
                options = _delete_ui_device(
                    self.config_entry.options,
                    user_input.get(CONF_MANAGED_DEVICE_NAME),
                )
                return self.async_create_entry(data=options)
            except InvalidEntitySelection:
                errors[CONF_MANAGED_DEVICE_NAME] = "device_not_found"

        return self.async_show_form(
            step_id="delete_device",
            data_schema=_select_device_schema(self.config_entry.options),
            errors=errors,
        )

    def _edit_reference_defaults(self, *args, **kwargs):
        """Retain direct-device helper semantics through every edit policy."""
        profile = (self._edit_entity_snapshot or {}).get(CONF_AUTO_HELPER)
        current = self._edit_current_defaults or self._edit_entity_snapshot or {}
        kwargs.setdefault(
            "boiler_temperature_calibration_enabled",
            current.get(bc.CALIBRATION_ENABLED, True),
        )
        kwargs.setdefault(
            "boiler_temperature_calibration_template",
            current.get(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE),
        )
        return _reference_entity_defaults(
            self.hass, *args,
            mirror_source=isinstance(profile, Mapping) and profile.get(CONF_SOURCE_DEVICE_COPY) is True,
            **kwargs,
        )

    async def async_step_edit_entity_source(self, user_input=None):
        """Choose an existing entity to prefill an edited virtual entity."""
        errors = _flow_errors(self, "edit_entity_source")
        if self._edit_device_name is None or self._edit_index is None:
            return await self.async_step_select_entity()

        try:
            self._resolve_edit_selection()
            entity = _get_ui_entity(
                self.config_entry.options,
                self._edit_device_name,
                self._edit_index,
            )
            current_defaults = _entity_form_defaults(
                self._edit_device_name,
                entity,
                self.config_entry.options,
            )
            self._edit_auto_helper_profile = _existing_auto_helper_profile(
                self.hass,
                entity,
                current_defaults,
            )
        except InvalidEntitySelection:
            return await self.async_step_select_entity()

        if user_input is not None:
            try:
                selected_sources = _normalize_reference_entity_ids(
                    user_input.get(CONF_REFERENCE_ENTITY_ID),
                )
                self._reference_defaults = self._edit_reference_defaults(
                    selected_sources,
                )
                self._edit_current_defaults = current_defaults
                self._edit_original_platform = current_defaults.get(CONF_PLATFORM)
                self._edit_target_device_name = user_input.get(
                    CONF_TARGET_DEVICE_NAME,
                )
                self._edit_source_entities = selected_sources
                self._edit_target_platform = None
                self._edit_cross_domain_conversion = False
                self._edit_platform_changed = False
                self._edit_sources_changed = selected_sources != _stored_entity_ids(
                    entity.get(CONF_SOURCE_ENTITIES),
                )
                if (
                    len(selected_sources) > 1
                    and self._reference_defaults[CONF_PLATFORM] == "sensor"
                    and _sensor_conversion_choices(selected_sources)
                ):
                    self._edit_target_platform = "sensor"
                    self._edit_cross_domain_conversion = (
                        self._edit_original_platform != "sensor"
                    )
                    self._edit_platform_changed = self._edit_cross_domain_conversion
                    self._edit_sources_changed = (
                        self._edit_sources_changed or self._edit_platform_changed
                    )
                    if not _sensor_conversion_choices(selected_sources, self.hass):
                        if _sensor_state_sources_support_numeric_conversion(
                            selected_sources, self.hass
                        ):
                            errors["base"] = "incompatible_sensor_sources"
                        else:
                            return await self.async_step_edit_entity_helper()
                    else:
                        return await self.async_step_edit_sensor_conversion()
                    return self.async_show_form(
                        step_id="edit_entity_source",
                        data_schema=_reference_entity_schema(
                            selected_sources,
                            _existing_device_options(
                                self.hass, self.config_entry.options
                            ),
                            user_input.get(CONF_TARGET_DEVICE_NAME, self._edit_device_name),
                        ),
                        errors=errors,
                    )
                if selected_sources and (
                    len(selected_sources) == 1
                    or _has_entity_type_choice(
                        selected_sources,
                        self._reference_defaults[CONF_PLATFORM],
                        self._edit_original_platform,
                    )
                ):
                    return await self.async_step_edit_entity_type()
                if self._edit_sources_changed or selected_sources:
                    return await self.async_step_edit_entity_helper()

                self._prepare_edit_entity_defaults(
                    helper_update_mode=HELPER_UPDATE_AUTO,
                )
                return await self.async_step_edit_entity()
            except InvalidEntityReference:
                errors[CONF_REFERENCE_ENTITY_ID] = "invalid_entity_id"

        return self.async_show_form(
            step_id="edit_entity_source",
            data_schema=_reference_entity_schema(
                (user_input or {}).get(CONF_REFERENCE_ENTITY_ID, _stored_entity_ids(entity.get(CONF_SOURCE_ENTITIES))),
                _existing_device_options(self.hass, self.config_entry.options),
                (user_input or {}).get(CONF_TARGET_DEVICE_NAME, self._edit_device_name),
            ),
            errors=errors,
        )

    async def async_step_edit_entity_type(self, user_input=None):
        """Choose the virtual entity domain for edited sources."""
        if (
            self._edit_current_defaults is None
            or self._edit_source_entities is None
            or not self._edit_source_entities
            or not self._reference_defaults
        ):
            return await self.async_step_edit_entity_source()

        errors = _flow_errors(self, "edit_entity_type")
        inferred_platform = self._reference_defaults[CONF_PLATFORM]
        current_platform = self._edit_current_defaults.get(CONF_PLATFORM)
        original_platform = self._edit_original_platform or current_platform
        if user_input is not None:
            target_platform = user_input[CONF_TARGET_ENTITY_TYPE]
            if original_platform in ("sensor", "number") and target_platform == "air_quality":
                return await self._async_add_air_quality_from_measurement()
            try:
                self._reference_defaults = self._edit_reference_defaults(
                    self._edit_source_entities,
                    target_platform,
                    (current_platform,),
                )
                self._edit_target_platform = target_platform
                self._edit_cross_domain_conversion = (
                    target_platform != inferred_platform
                )
                self._edit_platform_changed = target_platform != original_platform
                self._edit_sources_changed = (
                    self._edit_sources_changed or self._edit_platform_changed
                )
                if target_platform == "sensor" and _sensor_conversion_choices(
                    self._edit_source_entities
                ):
                    choices = _sensor_conversion_choices(
                        self._edit_source_entities, self.hass
                    )
                    if not choices:
                        if not _sensor_state_sources_support_numeric_conversion(
                            self._edit_source_entities, self.hass
                        ) and all(e.startswith("sensor.") for e in self._edit_source_entities):
                            return await self.async_step_edit_entity_helper()
                        errors["base"] = "incompatible_sensor_sources"
                    else:
                        return await self.async_step_edit_sensor_conversion()
                    return self.async_show_form(
                        step_id="edit_entity_type",
                        data_schema=_entity_type_schema(
                            self._edit_source_entities,
                            inferred_platform,
                            self._edit_target_platform or current_platform,
                        ),
                        errors=errors,
                    )
                return await self.async_step_edit_entity_helper()
            except InvalidEntityReference:
                errors["base"] = "source_unavailable"

        return self.async_show_form(
            step_id="edit_entity_type",
            data_schema=_entity_type_schema(
                self._edit_source_entities,
                inferred_platform,
                self._edit_target_platform or current_platform,
            ),
            errors=errors,
        )

    async def _async_add_air_quality_from_measurement(self):
        """Always preserve the measurement and prepare a separate category."""
        try:
            self._resolve_edit_selection()
            entity = _get_ui_entity(self.config_entry.options, self._edit_device_name, self._edit_index)
            source_id = _virtual_entity_id(entity)
            if entity.get(CONF_PLATFORM) not in ("sensor", "number") or not source_id:
                raise InvalidEntitySelection
        except InvalidEntitySelection:
            return await self.async_step_select_entity()
        try:
            defaults = _reference_entity_defaults(self.hass, [source_id], "air_quality", ("air_quality",))
        except InvalidEntityReference:
            result = await self.async_step_edit_entity_source()
            result["errors"] = {"base": "source_unavailable"}
            return result
        self._reference_defaults = defaults
        defaults = _with_existing_device_defaults(
            defaults, self.config_entry.options, self._edit_device_name, self.hass,
            config_entry_id=self.config_entry.entry_id,
        )
        defaults[CONF_ENTITY_NAME] = f"{entity.get(CONF_NAME, source_id)} - Air Quality"
        defaults[ATTR_ENTITY_ID] = "air_quality." + source_id.split(".", 1)[1]
        self._entity_defaults = _complete_domain_form_defaults(defaults)
        self._add_source_entities = [source_id]
        self._add_use_template_helper = True
        # This flow now owns a new entity, not a pending replacement. Clear
        # the edit routing state so later forms cannot return to type selection.
        self._edit_source_entities = None
        self._edit_device_name = None
        self._edit_index = None
        self._edit_selection_key = None
        self._edit_entity_snapshot = None
        self._edit_current_defaults = None
        self._edit_target_platform = None
        self._edit_original_platform = None
        self._aq_completed = None
        return await self.async_step_air_quality()

    async def async_step_edit_sensor_conversion(self, user_input=None):
        """Choose the native measurement used by an edited virtual sensor."""
        if self._edit_source_entities is None:
            return await self.async_step_edit_entity_source()
        choices = _sensor_conversion_choices(self._edit_source_entities, self.hass)
        if not choices:
            return await self.async_step_edit_entity_source()
        errors = _flow_errors(self, "edit_sensor_conversion")
        if user_input is not None:
            choice = _selected_sensor_conversion_choice(
                self._edit_source_entities, self.hass, user_input, choices
            )
            if choice is not None:
                self._reference_defaults = _apply_sensor_conversion_defaults(
                    self.hass,
                    self._reference_defaults,
                    choice,
                    user_input.get(
                        CONF_SENSOR_AGGREGATION,
                        SENSOR_AGGREGATION_AVERAGE,
                    ),
                )
                return await self.async_step_edit_entity_helper()
            errors["base"] = "incompatible_sensor_sources"
        return self.async_show_form(
            step_id="edit_sensor_conversion",
            data_schema=_sensor_conversion_schema(
                choices,
                _sensor_aggregation_from_defaults(self._edit_current_defaults or {}),
                submitted=user_input,
                current_defaults=self._edit_current_defaults,
            ),
            errors=errors,
        )

    def _prepare_edit_entity_defaults(self, *, helper_update_mode: str) -> None:
        """Apply the selected helper policy to the pending source change."""
        self._tracker_settings_done = False
        if self._edit_current_defaults is None or self._edit_source_entities is None:
            return
        self._edit_helper_update_mode = helper_update_mode
        if helper_update_mode == HELPER_UPDATE_KEEP:
            self._entity_defaults = _reference_edit_defaults(
                self._edit_current_defaults,
                {},
                None,
                source_entities_text="\n".join(self._edit_source_entities),
            )
            if self._edit_platform_changed:
                self._edit_auto_helper_profile = None
        else:
            auto_helper_profile = self._edit_auto_helper_profile
            if auto_helper_profile is None and (
                self._edit_platform_changed or self._edit_cross_domain_conversion
            ):
                # A type change needs compatible empty/missing fields even for
                # legacy entries without a saved helper baseline. An empty
                # baseline fills only absent fields and preserves nonempty
                # templates or actions the user previously customized.
                auto_helper_profile = _auto_helper_profile({})
            self._entity_defaults = _reference_edit_defaults(
                self._edit_current_defaults,
                self._reference_defaults,
                auto_helper_profile,
                force_template_helper=(helper_update_mode == HELPER_UPDATE_FORCE),
                source_entities_text=(
                    "\n".join(self._edit_source_entities)
                    if not self._reference_defaults
                    else None
                ),
            )
            if self._edit_sources_changed:
                self._edit_auto_helper_profile = _auto_helper_profile(
                    self._reference_defaults,
                )
        target_platform = self._reference_defaults.get(CONF_PLATFORM)
        if target_platform in VIRTUAL_ENTITY_DOMAINS:
            self._entity_defaults[CONF_PLATFORM] = target_platform
            self._entity_defaults = _align_form_entity_id_domain(
                self._entity_defaults,
            )
        self._entity_defaults = _with_existing_device_defaults(
            self._entity_defaults,
            self.config_entry.options,
            self._edit_target_device_name,
            self.hass,
            config_entry_id=self.config_entry.entry_id,
        )

    async def async_step_edit_entity_helper(self, user_input=None):
        """Choose automatic detection or forced helper regeneration."""
        if self._edit_current_defaults is None or self._edit_source_entities is None:
            return await self.async_step_edit_entity_source()

        if user_input is not None:
            try:
                _validate_entity_templates(self.hass, {
                    CONF_PLATFORM: "climate",
                    bc.FORMULA: user_input.get(bc.FORMULA),
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE: user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ),
                })
            except InvalidTemplate as err:
                return self.async_show_form(
                    step_id="edit_entity_helper",
                    data_schema=_helper_update_schema(user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    ), user_input),
                    errors={err.field_name: "invalid_template"},
                )
            try:
                if (
                    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    in self._reference_defaults
                ):
                    submitted_calibration = user_input.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    )
                    self._reference_defaults = self._edit_reference_defaults(
                        self._edit_source_entities,
                        self._reference_defaults.get(CONF_PLATFORM),
                        boiler_temperature_calibration_template=(
                            None
                            if submitted_calibration
                            == DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                            else submitted_calibration
                        ),
                        boiler_temperature_calibration_enabled=user_input.get(
                            bc.CALIBRATION_ENABLED,
                            self._reference_defaults.get(bc.CALIBRATION_ENABLED, True),
                        ),
                    )
                self._prepare_edit_entity_defaults(
                    helper_update_mode=user_input[CONF_HELPER_UPDATE_MODE],
                )
                self._entity_defaults.update(_submitted_boiler_feedback(user_input))
                self._edit_fan_source_role_choices = (
                    _fan_source_role_choices(
                        self.hass,
                        self._edit_source_entities,
                        self._reference_defaults.get(CONF_PLATFORM, ""),
                    )
                    if user_input[CONF_HELPER_UPDATE_MODE] != HELPER_UPDATE_KEEP
                    else {}
                )
                if self._edit_fan_source_role_choices:
                    return await self.async_step_fan_source_roles()
                self._edit_matter_fan_level_sources = (
                    _matter_fan_source_level_options(
                        self.hass,
                        self._edit_source_entities,
                        self._reference_defaults.get(CONF_PLATFORM, ""),
                    )
                    if user_input[CONF_HELPER_UPDATE_MODE] != HELPER_UPDATE_KEEP
                    else {}
                )
                if len(self._edit_matter_fan_level_sources) > 1:
                    return await self.async_step_matter_fan_source()
                if self._edit_matter_fan_level_sources:
                    self._edit_matter_fan_speed_source, self._edit_matter_fan_levels = (
                        next(iter(self._edit_matter_fan_level_sources.items()))
                    )
                    return await self.async_step_matter_fan_control_mode()
                return await self.async_step_edit_entity()
            except Exception:
                # A damaged legacy helper must not make the entity impossible
                # to edit. Keep the newly selected sources and current values,
                # then let the user repair templates in the normal form.
                _LOGGER.exception(
                    "Unable to apply Virtual Layer helper update; preserving "
                    "current templates (flow=%s, entry_id=%s)",
                    type(self).__name__,
                    getattr(self.config_entry, "entry_id", None) or "new",
                )
                fallback_defaults = dict(self._edit_current_defaults)
                fallback_defaults[CONF_SOURCE_ENTITIES_TEXT] = "\n".join(
                    self._edit_source_entities
                )
                self._edit_helper_update_mode = HELPER_UPDATE_KEEP
                if self._edit_platform_changed:
                    self._edit_auto_helper_profile = None
                self._entity_defaults = _with_existing_device_defaults(
                    fallback_defaults,
                    self.config_entry.options,
                    self._edit_target_device_name,
                    self.hass,
                    config_entry_id=self.config_entry.entry_id,
                )
                target_platform = self._reference_defaults.get(CONF_PLATFORM)
                if target_platform in VIRTUAL_ENTITY_DOMAINS:
                    self._entity_defaults[CONF_PLATFORM] = target_platform
                    self._entity_defaults = _align_form_entity_id_domain(
                        self._entity_defaults,
                    )
                errors = _flow_errors(
                    self,
                    "edit_entity",
                    {
                        "base": "helper_update_failed",
                    },
                )
                return self.async_show_form(
                    step_id="edit_entity",
                    data_schema=_entity_schema(self._entity_defaults, hass=self.hass, include_tracking=False),
                    errors=errors,
                )

        return self.async_show_form(
            step_id="edit_entity_helper",
            data_schema=_helper_update_schema(
                _boiler_calibration_form_default(
                    self._edit_current_defaults.get(
                        CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    )
                )
                if (
                    self._edit_current_defaults
                    and CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
                    in self._reference_defaults
                )
                else None,
                self._edit_current_defaults,
            ),
        )

    async def async_step_matter_fan_levels(self, user_input=None):
        """Choose Matter fan levels for either an added or edited entity."""
        if not self._edit_matter_fan_levels:
            return await self.async_step_add_matter_fan_levels(user_input)
        if not self._edit_source_entities:
            return await self.async_step_edit_entity()
        errors = _flow_errors(self, "matter_fan_levels")
        if user_input is not None:
            try:
                if not cv.boolean(user_input[CONF_USE_MATTER_FAN_LEVELS]):
                    self._entity_defaults = _apply_matter_fan_percentage_helper(
                        self._entity_defaults or {},
                        self._edit_matter_fan_speed_source
                        or self._edit_source_entities[0],
                    )
                    self._edit_auto_helper_profile = _auto_helper_profile(
                        self._entity_defaults,
                    )
                    return await self.async_step_edit_entity()
                selected = tuple(
                    int(user_input[field])
                    for field in (
                        CONF_MATTER_FAN_LOW_LEVEL,
                        CONF_MATTER_FAN_MEDIUM_LEVEL,
                        CONF_MATTER_FAN_HIGH_LEVEL,
                    )
                )
                self._entity_defaults = _apply_matter_fan_level_helper(
                    self._entity_defaults or {},
                    self._edit_matter_fan_speed_source or self._edit_source_entities[0],
                    selected,
                )
                self._edit_auto_helper_profile = _auto_helper_profile(
                    self._entity_defaults,
                )
                return await self.async_step_edit_entity()
            except (TypeError, ValueError, vol.Invalid):
                errors["base"] = "invalid_matter_fan_levels"
        return self.async_show_form(
            step_id="matter_fan_levels",
            data_schema=_matter_fan_level_schema(self._edit_matter_fan_levels),
            errors=errors,
        )

    async def async_step_matter_fan_control_mode(self, user_input=None):
        """Choose percentage control or the optional three-level profile."""
        is_edit = self._edit_source_entities is not None
        levels = (
            self._edit_matter_fan_levels if is_edit else self._add_matter_fan_levels
        )
        sources = self._edit_source_entities if is_edit else self._add_source_entities
        speed_source = (
            self._edit_matter_fan_speed_source
            if is_edit
            else self._add_matter_fan_speed_source
        )
        if not levels or not sources:
            return (
                await self.async_step_edit_entity()
                if is_edit
                else await self.async_step_entity()
            )
        if user_input is not None:
            mode = user_input.get(CONF_MATTER_FAN_CONTROL_MODE)
            if mode == MATTER_FAN_CONTROL_PERCENTAGE:
                self._entity_defaults = _apply_matter_fan_percentage_helper(
                    self._entity_defaults or {},
                    speed_source or sources[0],
                )
                if is_edit:
                    self._edit_auto_helper_profile = _auto_helper_profile(
                        self._entity_defaults
                    )
                    return await self.async_step_edit_entity()
                return await self.async_step_entity()
            if mode == MATTER_FAN_CONTROL_THREE_LEVELS:
                return await self.async_step_matter_fan_levels()
        return self.async_show_form(
            step_id="matter_fan_control_mode",
            data_schema=_matter_fan_control_mode_schema(),
        )

    async def async_step_edit_air_quality(self, user_input=None):
        """Configure Matter aggregate air quality while editing an entity."""
        return await self._aq_mode_step(user_input, edit=True)

    def _resolve_edit_selection(self) -> None:
        """Reject stale edits and follow the selected key after list changes."""
        if self._edit_selection_key is None:
            return
        device_name, index = _find_entity_by_selection_key(
            self.config_entry.options, self._edit_selection_key,
        )
        entity = _get_ui_entity(self.config_entry.options, device_name, index)
        if (
            device_name != self._edit_device_name
            or _plain_options(entity) != self._edit_entity_snapshot
        ):
            # Another flow moved or changed this entity. Reopen it to avoid
            # overwriting that change with this form's old values/metadata.
            raise InvalidEntitySelection
        self._edit_index = index

    async def async_step_recommended_formaldehyde_unit(self, user_input=None):
        """Let users repair legacy HCHO volume sensors without guessing values."""
        defaults = self._entity_defaults or {}
        choice = _formaldehyde_unit_upgrade_choice(self.hass, defaults)
        if choice is None:
            return await self.async_step_edit_entity()
        if user_input is not None:
            self._formaldehyde_unit_recommendation_seen = True
            if user_input.get("apply"):
                name = defaults.get(CONF_ENTITY_NAME)
                entity_id = defaults.get(ATTR_ENTITY_ID)
                device_name = defaults.get(CONF_DEVICE_NAME)
                defaults = _apply_sensor_conversion_defaults(self.hass, defaults, choice)
                # This is a unit repair, not a rename or an entity-ID change.
                defaults[CONF_ENTITY_NAME] = name
                defaults[ATTR_ENTITY_ID] = entity_id
                defaults[CONF_DEVICE_NAME] = device_name
                self._entity_defaults = defaults
            # The recommendation repairs the existing source binding. Keep the
            # edit router aligned with that binding so submitting the next form
            # cannot be misread as a new source selection and loop back into
            # type/helper steps before the statistics-policy step.
            self._edit_source_entities = _stored_entity_ids(
                self._entity_defaults.get(CONF_SOURCE_ENTITIES_TEXT)
            )
            return await self.async_step_edit_entity()
        return self.async_show_form(
            step_id="recommended_formaldehyde_unit",
            data_schema=vol.Schema({
                vol.Required("apply", default=True): selector.BooleanSelector(),
            }),
            description_placeholders={"source": choice[0][0]},
        )

    @meter_form
    async def async_step_edit_entity(self, user_input=None):
        """Edit a UI-managed virtual entity."""
        errors = _flow_errors(self, "edit_entity")
        if self._edit_device_name is None or self._edit_index is None:
            return await self.async_step_select_entity()

        if user_input is None and self._tracker_needs_settings(self._entity_defaults):
            return await self._async_tracker_start(edit=True)

        if user_input is None and self._aq_needs_setup(self._entity_defaults, True):
            return await self.async_step_edit_air_quality()

        if (user_input is None
                and not getattr(self, "_formaldehyde_unit_recommendation_seen", False)
                and _formaldehyde_unit_upgrade_choice(self.hass, self._entity_defaults or {})):
            return await self.async_step_recommended_formaldehyde_unit()

        if (
            user_input is None
            and self._edit_motion_hold_configured != tuple(_stored_entity_ids(
                (self._entity_defaults or {}).get(CONF_SOURCE_ENTITIES_TEXT)
            ))
            and self._entity_defaults is not None
            and _is_automatic_motion_helper(self._entity_defaults)
        ):
            return await self.async_step_edit_motion_hold()

        if user_input is not None:
            user_input = _flatten_entity_form_sections(user_input)
            user_input = _align_form_entity_id_domain(user_input)
            user_input = _merge_entity_form_defaults(
                user_input,
                self._entity_defaults,
            )
        if (user_input is not None and user_input.get(CONF_PLATFORM) == "air_quality"
                and (self._edit_entity_snapshot or {}).get(CONF_PLATFORM) in ("sensor", "number")):
            return await self._async_add_air_quality_from_measurement()
        if user_input is not None and self._aq_needs_setup(user_input, True):
            self._entity_defaults = _complete_domain_form_defaults(user_input)
            return await self.async_step_edit_air_quality()
        if user_input is not None and _needs_domain_specific_form(user_input):
            user_input = _complete_domain_form_defaults(user_input)
            self._entity_defaults = user_input
            if self._tracker_needs_settings(user_input):
                return await self._async_tracker_start(edit=getattr(self, "_edit_index", None) is not None)
            return self.async_show_form(
                step_id="edit_entity",
                data_schema=_entity_schema(user_input, hass=self.hass, include_tracking=False),
            )
        if user_input is not None:
            user_input = _with_hidden_native_template_defaults(
                user_input,
                self._entity_defaults,
            )
            try:
                self._resolve_edit_selection()
                current_entity = _get_ui_entity(
                    self.config_entry.options,
                    self._edit_device_name,
                    self._edit_index,
                )
                submitted_sources = _parse_source_entities(
                    user_input.get(CONF_SOURCE_ENTITIES_TEXT, ""),
                )
                sources_changed = submitted_sources != self._edit_source_entities
                target_platform = user_input.get(CONF_PLATFORM)
                target_platform_changed = (
                    len(submitted_sources) == 1
                    and bool(self._reference_defaults)
                    and target_platform in VIRTUAL_ENTITY_DOMAINS
                    and target_platform != self._reference_defaults.get(CONF_PLATFORM)
                )
                if sources_changed or target_platform_changed:
                    _validate_mergeable_source_entities(
                        submitted_sources,
                        CONF_SOURCE_ENTITIES_TEXT,
                    )
                    # Validate the complete pending edit first so dependency
                    # cycles and malformed input remain attached to the
                    # detailed form fields instead of the source picker.
                    await _async_build_entity_config(
                        self.hass,
                        user_input,
                        _virtual_entity_id(current_entity),
                    )
                    inferred_reference_defaults: dict[str, Any] = {}
                    try:
                        inferred_reference_defaults = self._edit_reference_defaults(
                            submitted_sources,
                        )
                        if (
                            len(submitted_sources) == 1
                            and target_platform in VIRTUAL_ENTITY_DOMAINS
                        ):
                            self._reference_defaults = self._edit_reference_defaults(
                                submitted_sources,
                                target_platform,
                                (target_platform,),
                            )
                        else:
                            self._reference_defaults = inferred_reference_defaults
                    except InvalidEntityReference:
                        # Valid future or unloaded entities cannot prefill a
                        # helper yet, but users can still keep current Jinja.
                        self._reference_defaults = {}
                    self._edit_current_defaults = user_input
                    # The detailed form is now authoritative. Reapplying the
                    # source-step Device choice would discard metadata edits.
                    self._edit_target_device_name = None
                    self._edit_source_entities = submitted_sources
                    self._edit_target_platform = (
                        target_platform
                        if target_platform in VIRTUAL_ENTITY_DOMAINS
                        else None
                    )
                    self._edit_cross_domain_conversion = (
                        len(submitted_sources) == 1
                        and self._edit_target_platform is not None
                        and self._edit_target_platform
                        != inferred_reference_defaults.get(CONF_PLATFORM)
                    )
                    self._edit_platform_changed = (
                        self._edit_target_platform is not None
                        and self._edit_target_platform != self._edit_original_platform
                    )
                    self._edit_sources_changed = True
                    if (
                        sources_changed
                        and len(submitted_sources) == 1
                        and self._reference_defaults
                    ):
                        return await self.async_step_edit_entity_type()
                    return await self.async_step_edit_entity_helper()

                device_name, entity = await _async_build_entity_config(
                    self.hass,
                    user_input,
                    _virtual_entity_id(current_entity),
                )
                _set_auto_helper_profile(
                    entity,
                    user_input,
                    (
                        {}
                        if self._edit_helper_update_mode == HELPER_UPDATE_KEEP
                        else self._reference_defaults
                    ),
                    (
                        self._edit_auto_helper_profile
                        if self._edit_helper_update_mode == HELPER_UPDATE_KEEP
                        else (
                            _auto_helper_profile({})
                            if self._edit_sources_changed
                            and not self._reference_defaults
                            else self._edit_auto_helper_profile
                        )
                    ),
                )
                device_config = _build_device_config(
                    user_input, device_name, self.hass, config_entry_id=self.config_entry.entry_id
                )
                self._resolve_edit_selection()
                options = _replace_ui_entity(
                    self.config_entry.options,
                    self._edit_device_name,
                    self._edit_index,
                    device_name,
                    entity,
                    device_config,
                )
                if (current_entity.get(CONF_PLATFORM) == "sensor"
                        and entity.get(CONF_PLATFORM) == "sensor"
                        and (unit_history.unit_definition(current_entity) != unit_history.unit_definition(entity)
                             or not unit_history.configured_unit(self.hass, entity)[1])):
                    self._unit_edit = (device_name, entity, device_config)
                    self._unit_options_snapshot = _plain_options(self.config_entry.options)
                    self._unit_old_id = _virtual_entity_id(current_entity)
                    self._unit_metadata = await unit_history.statistics_snapshot(self.hass, self._unit_old_id)
                    if (unit_history.unit_definition(current_entity) == unit_history.unit_definition(entity)
                            and not (self._unit_metadata or {}).get("unit_of_measurement")):
                        return self.async_create_entry(data=options)
                    self._unit_resolved, self._unit_target = unit_history.configured_unit(self.hass, entity)
                    self._unit_previous = unit_history.configured_unit(self.hass, current_entity)[1]
                    return await self.async_step_unit_change()
                return self.async_create_entry(data=options)
            except InvalidJson as err:
                errors[err.field_name] = "invalid_json"
            except InvalidTemplate as err:
                errors[err.field_name] = "invalid_template"
            except InvalidEntityReference as err:
                errors[err.field_name] = "invalid_entity_id"
            except InvalidEntityId:
                errors[ATTR_ENTITY_ID] = "invalid_entity_id"
            except EntityIdAlreadyUsed:
                errors[ATTR_ENTITY_ID] = "entity_id_used"
            except AirQualityConversionRequiresNewEntity:
                errors["base"] = "air_quality_requires_new_entity"
            except InvalidDomainOptions:
                errors[_domain_options_error_field(user_input)] = (
                    "invalid_domain_options"
                )
            except InvalidFieldValue as err:
                errors[err.field_name] = err.error_code
            except InvalidConfigurationUrl:
                errors[CONF_DEVICE_CONFIGURATION_URL] = "invalid_configuration_url"
            except MissingDeviceName:
                errors[CONF_DEVICE_NAME] = "required"
            except MissingEntityName:
                errors[CONF_ENTITY_NAME] = "required"
            except InvalidEntitySelection:
                errors["base"] = "entity_not_found"

        if user_input is not None:
            self._entity_defaults = user_input
        defaults = user_input
        if defaults is None:
            if self._entity_defaults is not None:
                defaults = self._entity_defaults
            else:
                try:
                    entity = _get_ui_entity(
                        self.config_entry.options,
                        self._edit_device_name,
                        self._edit_index,
                    )
                    defaults = _entity_form_defaults(
                        self._edit_device_name,
                        entity,
                        self.config_entry.options,
                    )
                except InvalidEntitySelection:
                    return await self.async_step_select_entity()

        return self.async_show_form(
            step_id="edit_entity",
            data_schema=_entity_schema(defaults, hass=self.hass, include_tracking=False),
            errors=errors,
        )

    async def async_step_unit_change(self, user_input=None):
        """Require an explicit history policy before saving a sensor unit edit."""
        if not hasattr(self, "_unit_edit"):
            return await self.async_step_select_entity()
        errors = {}
        device_name, entity, device_config = self._unit_edit
        choices = ["keep"]
        metadata = self._unit_metadata
        recorded_unit = aq_options.normalize_unit(metadata.get("unit_of_measurement")) if metadata else None
        can_restore = bool(recorded_unit and metadata.get("source") == "recorder"
                           and self._unit_old_id == _virtual_entity_id(entity))
        if can_restore:
            choices.insert(0, "restore")
        if (self._unit_resolved and metadata and metadata.get("source") == "recorder"
                and unit_history.entity_unit_available(self.hass, self._unit_old_id)
                and self._unit_old_id == _virtual_entity_id(entity)
                and metadata.get("unit_of_measurement") != self._unit_target):
            choices.append("relabel")
            from homeassistant.components.recorder.statistics import can_convert_units
            if can_convert_units(metadata.get("unit_class"), metadata.get("unit_of_measurement"), self._unit_target):
                choices.append("convert")
        if user_input is not None:
            policy = user_input.get("history_policy")
            try:
                self._resolve_edit_selection()
                if _plain_options(self.config_entry.options) != self._unit_options_snapshot:
                    raise InvalidEntitySelection
                if policy not in choices or (policy not in ("keep", "restore") and user_input.get("confirm_history") is not True):
                    raise ValueError("Explicit history confirmation required")
                if policy == "restore":
                    if await unit_history.statistics_snapshot(self.hass, self._unit_old_id) != metadata:
                        raise ValueError("Statistics changed; reopen this step")
                    entity = copy.deepcopy(entity)
                    entity[CONF_UNIT_OF_MEASUREMENT] = recorded_unit
                    templates = entity.setdefault(CONF_NATIVE_TEMPLATES, {})
                    for key in ("unit", "unit_of_measurement", "native_unit_of_measurement"):
                        templates.pop(key, None)
                    templates["native_unit_of_measurement"] = _literal_template(recorded_unit)
                elif policy != "keep" and unit_history.configured_unit(self.hass, entity) != (True, self._unit_target):
                    raise ValueError("The template unit changed; reopen this step")
                options = _replace_ui_entity(self.config_entry.options, self._edit_device_name,
                    self._edit_index, device_name, entity, device_config)
                # All entity validation is complete before touching statistics.
                await unit_history.apply_statistics_policy(self.hass, self._unit_old_id,
                    "keep" if policy == "restore" else policy, self._unit_target, metadata)
                return self.async_create_entry(data=options)
            except InvalidEntitySelection:
                return self.async_abort(reason="entity_not_found")
            except (ValueError, TimeoutError, exceptions.HomeAssistantError):
                errors["base"] = "unit_history_failed"
        return self.async_show_form(step_id="unit_change", errors=errors,
            description_placeholders={"entity_id": self._unit_old_id,
                "old_unit": str(self._unit_previous), "new_unit": str(self._unit_target) if self._unit_resolved else "?",
                "statistics_unit": str(metadata.get("unit_of_measurement")) if metadata else "—"},
            data_schema=vol.Schema({
                vol.Required("history_policy", default="restore" if can_restore and not self._unit_target else "keep"): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=choices, translation_key="unit_history_policy")),
                vol.Optional("confirm_history", default=False): bool,
            }))

    async def async_step_edit_motion_hold(self, user_input=None):
        """Update the hold time for an existing generated motion helper."""
        errors = _flow_errors(self, "edit_motion_hold")
        if user_input is not None:
            try:
                self._entity_defaults = _apply_motion_hold_minutes(
                    self._entity_defaults or {},
                    user_input[CONF_MOTION_HOLD_MINUTES],
                    user_input[CONF_MOTION_DETECTION_LOGIC],
                )
                self._edit_motion_hold_configured = tuple(_stored_entity_ids(
                    self._entity_defaults.get(CONF_SOURCE_ENTITIES_TEXT)
                ))
                return await self.async_step_edit_entity()
            except (InvalidDomainOptions, KeyError):
                errors[CONF_MOTION_HOLD_MINUTES] = "invalid_domain_options"
        return self.async_show_form(
            step_id="edit_motion_hold",
            data_schema=_motion_hold_schema(self._entity_defaults or {}),
            errors=errors,
        )


class GroupNameAlreadyUsed(exceptions.HomeAssistantError):
    """Error indicating group name already used."""


class MissingGroupName(exceptions.HomeAssistantError):
    """Error indicating an empty Device group name."""


class MissingDeviceName(exceptions.HomeAssistantError):
    """Error indicating missing device name."""


class MissingEntityName(exceptions.HomeAssistantError):
    """Error indicating missing entity name."""


class InvalidFieldValue(exceptions.HomeAssistantError):
    """A form field contains a value that cannot be used at runtime."""

    def __init__(self, field_name, error_code=None):
        self.field_name = field_name
        self.error_code = error_code or {
            CONF_ICON: "invalid_icon",
            CONF_PULL_INTERVAL: "invalid_pull_interval",
            CONF_DIAGNOSTIC_INTERVAL: "invalid_attribute_interval",
            CONF_ATTRIBUTE_CLEANUP_INTERVAL: "invalid_attribute_interval",
            CONF_DIAGNOSTIC_ATTRIBUTES: "invalid_diagnostic_attributes",
            CONF_DEVICE_VIA_DEVICE_ID: "invalid_parent_device",
        }[field_name]


class InvalidConfigurationUrl(exceptions.HomeAssistantError):
    """An optional device configuration URL is invalid."""


class InvalidJson(exceptions.HomeAssistantError):
    """Error indicating an invalid JSON field."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name)
        self.field_name = field_name


class InvalidTemplate(exceptions.HomeAssistantError):
    """Error indicating invalid Jinja syntax in a form field."""

    def __init__(
        self,
        field_name: str,
        template_name: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(field_name)
        self.field_name = field_name
        self.template_name = template_name or field_name
        self.reason = reason


class InvalidEntityReference(exceptions.HomeAssistantError):
    """Error indicating an invalid source entity reference."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name)
        self.field_name = field_name


class InvalidEntityId(exceptions.HomeAssistantError):
    """Error indicating an invalid entity ID."""


class EntityIdAlreadyUsed(exceptions.HomeAssistantError):
    """Error indicating an entity ID is already owned by another entity."""


class InvalidDomainOptions(exceptions.HomeAssistantError):
    """Error indicating invalid domain-specific options."""


class AirQualityConversionRequiresNewEntity(InvalidDomainOptions):
    """A measurement must not be replaced by a categorical entity on edit."""


class InvalidEntitySelection(exceptions.HomeAssistantError):
    """Error indicating an invalid entity selection."""
