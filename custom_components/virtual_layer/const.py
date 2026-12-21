"""Constants for the virtual layer component. """

from collections.abc import Mapping

from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_RESTORED,
    CONF_ICON,
)

COMPONENT_DOMAIN = "virtual_layer"
COMPONENT_SERVICES = "virtual_layer-services"
COMPONENT_MANUFACTURER = "VIRTUAL_DEVICE"
COMPONENT_MODEL = "virtual_layer"

ATTR_AVAILABLE = 'available'
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_DEVICES = "devices"
ATTR_DEVICE_ATTRIBUTES = "device_attributes"
ATTR_DEVICE_ID = "device_id"
ATTR_ENTITIES = "entities"
ATTR_ENTITY_KEY = "entity_key"
ATTR_GROUP_NAME = "group_name"
ATTR_PARENT_ID = "parent_id"
ATTR_PERSISTENT = 'persistent'
ATTR_UNIQUE_ID = 'unique_id'
ATTR_VALUE = "value"
ATTR_VERSION = "version"
ATTR_ATTRIBUTES = "attributes"
ATTR_VIRTUAL_ATTRIBUTES = "virtual_attributes"
ATTR_CONFIGURED_VIRTUAL_ATTRIBUTES = "configured_virtual_attributes"
ATTR_RUNTIME_VIRTUAL_ATTRIBUTES = "runtime_virtual_attributes"
ATTR_DIAGNOSTIC_ATTRIBUTE_RETENTION = "diagnostic_attribute_retention"

RESERVED_VIRTUAL_ATTRIBUTE_NAMES = frozenset({
    ATTR_AVAILABLE,
    ATTR_CONFIGURED_VIRTUAL_ATTRIBUTES,
    ATTR_RUNTIME_VIRTUAL_ATTRIBUTES,
    ATTR_DIAGNOSTIC_ATTRIBUTE_RETENTION,
    ATTR_ENTITY_ID,
    ATTR_PERSISTENT,
    ATTR_UNIQUE_ID,
    ATTR_VIRTUAL_ATTRIBUTES,
    "source_entities",
    "source_configuration",
    "source_diagnostics",
    "source_diagnostics_truncated",
})

# Home Assistant owns these state attributes. Camera/image access metadata is
# short-lived and restored is an internal marker, so copying any of them into
# user attributes or Jinja templates produces stale secrets or invalid legacy
# templates. Dedicated native properties such as entity_picture remain valid.
TRANSIENT_SOURCE_ATTRIBUTE_NAMES = frozenset({
    "command_status", "command_target", "command_sources", "command_sources_truncated",
    "previous_command_status",
    ATTR_RESTORED,
    "access_token",
    "entity_picture",
})

EXCLUDED_VIRTUAL_ATTRIBUTE_NAMES = (
    RESERVED_VIRTUAL_ATTRIBUTE_NAMES | TRANSIENT_SOURCE_ATTRIBUTE_NAMES
)

RESERVED_NATIVE_TEMPLATE_NAMES = frozenset({
    "device_info",
    "entity_id",
    "hass",
    "name",
    "platform",
    "unique_id",
})

CONF_CLASS = "class"
CONF_ATTRIBUTE = "attribute"
CONF_ATTRIBUTE_SOURCES = "attribute_sources"
CONF_INITIAL_AVAILABILITY = "initial_availability"
CONF_ATTRIBUTES = "attributes"
CONF_AUTO_HELPER = "auto_helper"
CONF_ATTRIBUTE_TEMPLATES = "attribute_templates"
CONF_COMMAND_ACTIONS = "command_actions"
CONF_AVAILABILITY_TEMPLATE = "availability_template"
CONF_DIAGNOSTIC_SOURCE_ENTITY = "diagnostic_source_entity"
CONF_SOURCE_DIAGNOSTICS = "_source_diagnostics"
CONF_EVENT_HOOKS = "event_hooks"
CONF_ICON_TEMPLATE = "icon_template"
CONF_INITIAL_VALUE = "initial_value"
CONF_LOCATION_HELPER = "location_helper"
CONF_MOTION_HOLD_MINUTES = "motion_hold_minutes"
CONF_MOTION_DETECTION_LOGIC = "motion_detection_logic"
CONF_ONVIF_PATROL_ENABLED = "onvif_patrol_enabled"
CONF_ONVIF_PATROL_TARGET = "onvif_patrol_target"
CONF_ONVIF_PATROL_MODE = "onvif_patrol_mode"
CONF_ONVIF_PATROL_INTERVAL = "onvif_patrol_interval"
CONF_ONVIF_PATROL_DISTANCE = "onvif_patrol_distance"
CONF_ONVIF_PATROL_SPEED = "onvif_patrol_speed"
CONF_ONVIF_PATROL_PAN_MIN = "onvif_patrol_pan_min"
CONF_ONVIF_PATROL_PAN_MAX = "onvif_patrol_pan_max"
CONF_ONVIF_PATROL_TILT_MIN = "onvif_patrol_tilt_min"
CONF_ONVIF_PATROL_TILT_MAX = "onvif_patrol_tilt_max"
CONF_FRIGATE_RECORDING_SWITCH = "frigate_recording_switch"
CONF_FRIGATE_MODE_SELECT = "frigate_mode_select"
CONF_FRIGATE_MQTT_RECORDINGS_TOPIC = "frigate_mqtt_recordings_topic"
# Optional local alarm code. Persisted only in config-entry options, never
# published as an attribute, diagnostic or template variable.
CONF_ALARM_CODE = "alarm_code"
ALARM_CODE_MAX_LENGTH = 64
CAMERA_PATROL_FORM_FIELDS = (
    CONF_FRIGATE_MODE_SELECT,
    "patrol_auto_cycle", "patrol_on_seconds", "patrol_off_seconds",
    "patrol_recording_scope", "patrol_settle_seconds",
    CONF_ONVIF_PATROL_ENABLED, CONF_ONVIF_PATROL_TARGET,
    CONF_ONVIF_PATROL_MODE, CONF_ONVIF_PATROL_INTERVAL,
    CONF_ONVIF_PATROL_SPEED, CONF_ONVIF_PATROL_PAN_MIN,
    CONF_ONVIF_PATROL_PAN_MAX, CONF_ONVIF_PATROL_TILT_MIN,
    CONF_ONVIF_PATROL_TILT_MAX, CONF_FRIGATE_RECORDING_SWITCH,
    CONF_FRIGATE_MQTT_RECORDINGS_TOPIC, "frigate_recording_during_patrol",
    "frigate_motion_during_patrol",
)
CONF_FRIGATE_MOTION_SWITCH = "frigate_motion_switch"
CONF_FRIGATE_RECORDING_DURING_PATROL = "frigate_recording_during_patrol"
CONF_FRIGATE_MOTION_DURING_PATROL = "frigate_motion_during_patrol"
CONF_PRESENCE_CLASSIFICATION = "presence_classification"
CONF_POLYGONAL_ZONE = "polygonal_zone"
CONF_POLYGON_GEOJSON = "geojson"
CONF_POLYGON_FILES = "files"
CONF_POLYGON_PERSON_ENTITY = "person_entity_id"
CONF_POLYGON_STRATEGY = "strategy"
CONF_POLYGON_TRACKER_RULES = "tracker_rules"
CONF_POLYGON_AWAY_STATE = "away_state"
CONF_POLYGON_DISTANCE_METERS = "distance_threshold_meters"
CONF_POLYGON_ESPRESENSE_ANCHORS = "espresense_anchors"
CONF_DAWARICH = "dawarich"
CONF_DAWARICH_URL = "url"
CONF_DAWARICH_API_KEY = "api_key"
CONF_DAWARICH_AUTH_MODE = "auth_mode"
CONF_DAWARICH_POLL_INTERVAL = "poll_interval"
CONF_DAWARICH_HISTORY_LIMIT = "history_limit"
CONF_DAWARICH_PERSON_ENTITY = "person_entity_id"
CONF_DAWARICH_MEMBER = "member"
CONF_DAWARICH_VERIFY_SSL = "verify_ssl"
CONF_DAWARICH_REQUEST_TIMEOUT = "request_timeout"
CONF_DAWARICH_INCLUDE_VISITS = "include_visits"
CONF_DAWARICH_VISIT_LOOKBACK_DAYS = "visit_lookback_days"
CONF_DAWARICH_MAX_AGE_SECONDS = "max_age_seconds"
CONF_DAWARICH_MAX_ACCURACY = "max_accuracy"
CONF_LOCAL_PRESENCE = "local_presence"
CONF_MAX = "max"
CONF_MIN = "min"
CONF_NAME = "name"
CONF_OPEN_CLOSE_DURATION = "open_close_duration"
CONF_OPEN_CLOSE_TICK = "open_close_tick"
CONF_PERSISTENT = "persistent"
CONF_PULL_INTERVAL = "pull_interval"
CONF_DIAGNOSTIC_INTERVAL = "diagnostic_interval"
CONF_DIAGNOSTIC_DETAILS = "diagnostic_details"
CONF_DIAGNOSTIC_DETAILS_UNTIL = "_diagnostic_details_until"
CONF_ATTRIBUTE_CLEANUP_INTERVAL = "attribute_cleanup_interval"
CONF_DIAGNOSTIC_ATTRIBUTES = "diagnostic_attributes"
CONF_DEBUG_TARGET = "_debug_target_unique_id"
DEFAULT_DIAGNOSTIC_INTERVAL = 300
CONF_SOURCE_ENTITIES = "source_entities"
CONF_MEDIA_PLAYER_SOURCE_PRIORITIES = "media_player_source_priorities"
CONF_MEDIA_PLAYER_SOURCE_PRIORITY = "media_player_source_priority"
CONF_LIGHT_RESPONSE_DELAY = "light_response_delay"
CONF_LIGHT_RESPONSE_RETRIES = "light_response_retries"
CONF_LIGHT_IGNORE_UNRESPONSIVE = "light_ignore_unresponsive"
CONF_LIGHT_STATE_MODE = "light_state_mode"
CONF_LIGHT_OPTIMISTIC_WINDOW = "light_optimistic_window"
CONF_LIGHT_DISPATCH_TIMEOUT = "light_dispatch_timeout"
CONF_LIGHT_FEEDBACK_TIMEOUT = "light_feedback_timeout"
CONF_LIGHT_COMMAND_TIMEOUT = "light_command_timeout"
LIGHT_COMMAND_OPTIONS = {
    CONF_LIGHT_STATE_MODE: "observed",
    CONF_LIGHT_OPTIMISTIC_WINDOW: 1,
    CONF_LIGHT_DISPATCH_TIMEOUT: 10,
    CONF_LIGHT_FEEDBACK_TIMEOUT: 10,
    CONF_LIGHT_COMMAND_TIMEOUT: 30,
}
CONF_TEMPLATE_SOURCES = "template_sources"
CONF_NATIVE_TEMPLATES = "native_templates"
CONF_AIR_QUALITY_LOGIC = "air_quality_logic"
CONF_VALUE_TEMPLATE = "value_template"
CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE = "boiler_temperature_calibration_template"
CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID = "boiler_room_temperature_entity_id"
CONF_MANUFACTURER = "manufacturer"
CONF_MODEL = "model"
CONF_HW_VERSION = "hw_version"
CONF_SERIAL_NUMBER = "serial_number"
CONF_SW_VERSION = "sw_version"
CONF_CONFIGURATION_URL = "configuration_url"
CONF_SUGGESTED_AREA = "suggested_area"
CONF_VIA_DEVICE_ID = "via_device_id"

# Options supplied through the UI's domain-options JSON are kept separate from
# Virtual Layer storage and template configuration. Generic domains expose the
# remaining options as state attributes.
GENERIC_ENTITY_OPTION_EXCLUDED_KEYS = frozenset({
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_ENTITY_KEY,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIQUE_ID,
    CONF_ATTRIBUTE_SOURCES,
    CONF_ATTRIBUTE_TEMPLATES,
    CONF_COMMAND_ACTIONS,
    CONF_ATTRIBUTES,
    CONF_AUTO_HELPER,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_CLASS,
    CONF_DIAGNOSTIC_SOURCE_ENTITY,
    CONF_SOURCE_DIAGNOSTICS,
    CONF_EVENT_HOOKS,
    CONF_HW_VERSION,
    CONF_ICON,
    CONF_ICON_TEMPLATE,
    CONF_INITIAL_AVAILABILITY,
    CONF_INITIAL_VALUE,
    CONF_MANUFACTURER,
    CONF_MODEL,
    CONF_NAME,
    CONF_PERSISTENT,
    CONF_PULL_INTERVAL,
    CONF_DIAGNOSTIC_INTERVAL,
    CONF_DIAGNOSTIC_DETAILS,
    CONF_DIAGNOSTIC_DETAILS_UNTIL,
    CONF_ATTRIBUTE_CLEANUP_INTERVAL,
    CONF_DIAGNOSTIC_ATTRIBUTES,
    CONF_DEBUG_TARGET,
    CONF_SERIAL_NUMBER,
    CONF_CONFIGURATION_URL,
    CONF_SUGGESTED_AREA,
    CONF_SOURCE_ENTITIES,
    CONF_SW_VERSION,
    CONF_TEMPLATE_SOURCES,
    CONF_NATIVE_TEMPLATES,
    CONF_AIR_QUALITY_LOGIC,
    CONF_VIA_DEVICE_ID,
    CONF_VALUE_TEMPLATE,
    "unit_of_measurement",
    "platform",
    "state_class",
})


def generic_entity_options(config: Mapping) -> dict:
    """Extract user-supplied generic domain options from an entity config."""
    return {
        key: value
        for key, value in config.items()
        if isinstance(key, str)
        and key not in GENERIC_ENTITY_OPTION_EXCLUDED_KEYS
        and key not in RESERVED_VIRTUAL_ATTRIBUTE_NAMES
    }

DEFAULT_AVAILABILITY = True
DEFAULT_PERSISTENT = True
STARTUP_SOURCE_GRACE_SECONDS = 180
DIAGNOSTIC_UNIQUE_ID_MARKER = ".virtual_layer_diagnostic."


def native_feature_mask(value) -> int:
    """Parse capability bits without silently truncating or enabling all bits."""
    if isinstance(value, bool):
        raise ValueError("supported_features must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as err:
        raise ValueError("supported_features must be a non-negative integer") from err
    if parsed < 0 or isinstance(value, float) and value != parsed:
        raise ValueError("supported_features must be a non-negative integer")
    return parsed

VIRTUAL_ENTITY_DOMAINS = [
    "ai_task",
    "air_quality",
    "alarm_control_panel",
    "assist_satellite",
    "binary_sensor",
    "button",
    "calendar",
    "camera",
    "climate",
    "conversation",
    "cover",
    "date",
    "datetime",
    "device_tracker",
    "event",
    "fan",
    "geolocation",
    "humidifier",
    "image",
    "image_processing",
    "infrared",
    "lawn_mower",
    "light",
    "lock",
    "media_player",
    "notify",
    "number",
    "radio_frequency",
    "remote",
    "scene",
    "select",
    "sensor",
    "siren",
    "stt",
    "switch",
    "tag",
    "text",
    "time",
    "todo",
    "tts",
    "update",
    "vacuum",
    "valve",
    "wake_word",
    "water_heater",
    "weather",
]

STATE_ONLY_ENTITY_DOMAINS = [
    "ai_task",
    "assist_satellite",
    "conversation",
    "geolocation",
    "image_processing",
    "infrared",
    "radio_frequency",
    "tag",
    "tts",
]

# Public native commands implemented by each virtual platform. Config flows and
# damaged-data recovery use this without importing platform modules on HA's loop.
VIRTUAL_ENTITY_COMMANDS = {
    "alarm_control_panel": frozenset({
        "alarm_arm_away", "alarm_arm_custom_bypass", "alarm_arm_home",
        "alarm_arm_night", "alarm_arm_vacation", "alarm_disarm", "alarm_trigger",
    }),
    "button": frozenset({"press"}),
    "camera": frozenset({
        "disable_motion_detection", "enable_motion_detection", "start_patrol",
        "stop_patrol", "turn_off", "turn_on",
    }),
    "climate": frozenset({
        "set_fan_mode", "set_humidity", "set_hvac_mode", "set_preset_mode",
        "set_swing_horizontal_mode", "set_swing_mode", "set_temperature",
        "turn_off", "turn_on",
    }),
    "cover": frozenset({
        "close_cover", "close_cover_tilt", "open_cover", "open_cover_tilt",
        "set_cover_position", "set_cover_tilt_position", "stop_cover",
        "stop_cover_tilt",
    }),
    "date": frozenset({"set_value"}),
    "datetime": frozenset({"set_value"}),
    "fan": frozenset({
        "oscillate", "set_direction", "set_percentage", "set_preset_mode",
        "turn_off", "turn_on",
    }),
    "humidifier": frozenset({"set_humidity", "set_mode", "turn_off", "turn_on"}),
    "lawn_mower": frozenset({"dock", "pause", "start_mowing"}),
    "light": frozenset({"turn_off", "turn_on"}),
    "lock": frozenset({"lock", "open", "unlock"}),
    "media_player": frozenset({
        "media_next_track", "media_pause", "media_play", "media_previous_track",
        "media_stop", "mute_volume", "select_source", "select_sound_mode",
        "set_repeat", "set_shuffle", "set_volume_level", "turn_off", "turn_on",
        "volume_down", "volume_up",
    }),
    "number": frozenset({"set_native_value"}),
    "remote": frozenset({"send_command", "turn_off", "turn_on"}),
    "select": frozenset({"select_option"}),
    "siren": frozenset({"turn_off", "turn_on"}),
    "switch": frozenset({"turn_off", "turn_on"}),
    "text": frozenset({"set_value"}),
    "time": frozenset({"set_value"}),
    "update": frozenset({"install", "release_notes"}),
    "vacuum": frozenset({
        "clean_spot", "locate", "pause", "return_to_base", "send_command",
        "set_fan_speed", "start", "stop",
    }),
    "valve": frozenset({
        "close_valve", "open_valve", "set_valve_position", "stop_valve",
    }),
    "water_heater": frozenset({
        "set_operation_mode", "set_temperature", "turn_away_mode_off",
        "turn_away_mode_on", "turn_off", "turn_on",
    }),
}

# A deliberately small compatibility contract for power-only aliases. These
# domains share turn_on/turn_off semantics even when their richer service data
# is not interchangeable (for example, fan percentage versus light brightness).
CROSS_DOMAIN_POWER_SOURCE_DOMAINS = frozenset({
    "fan",
    "humidifier",
    "input_boolean",
    "light",
    "switch",
})
CROSS_DOMAIN_POWER_TARGET_DOMAINS = frozenset({"fan", "light", "switch"})

# Most virtual command names match Home Assistant service names. These are the
# small set where the entity method contract and service API use different
# names. They are shared by config-flow helper generation and the runtime
# fallback used by existing entries without generated command actions.
VIRTUAL_ENTITY_PROXY_SERVICE_OVERRIDES = {
    ("media_player", "mute_volume"): "volume_mute",
    ("media_player", "set_repeat"): "repeat_set",
    ("media_player", "set_shuffle"): "shuffle_set",
    ("media_player", "set_volume_level"): "volume_set",
    ("number", "set_native_value"): "set_value",
    ("water_heater", "turn_away_mode_off"): "set_away_mode",
    ("water_heater", "turn_away_mode_on"): "set_away_mode",
}
VIRTUAL_ENTITY_PROXY_DATA_RENAMES = {
    ("date", "set_value"): {"value": "date"},
    ("datetime", "set_value"): {"value": "datetime"},
    ("media_player", "mute_volume"): {"mute": "is_volume_muted"},
    ("media_player", "set_volume_level"): {"volume": "volume_level"},
    ("time", "set_value"): {"value": "time"},
}
VIRTUAL_ENTITY_PROXY_FIXED_DATA = {
    ("water_heater", "turn_away_mode_off"): {"away_mode": False},
    ("water_heater", "turn_away_mode_on"): {"away_mode": True},
}
VIRTUAL_ENTITY_NON_SERVICE_COMMANDS = frozenset({
    ("camera", "start_patrol"),
    ("camera", "stop_patrol"),
    ("update", "release_notes"),
})


def default_meta_file(hass) -> str:
    return hass.config.path(".storage/virtual_layer.meta.json")
