"""
This component provides support for a virtual climate entity.

"""

from __future__ import annotations

import ast
import asyncio
import logging
import math
import re
from collections.abc import Callable, Mapping
from typing import Any
from types import SimpleNamespace
from datetime import timedelta

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.climate import (
    DOMAIN as PLATFORM_DOMAIN,
)
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
)
from homeassistant.components.climate.const import (
    ATTR_HUMIDITY,
    ATTR_HVAC_MODE,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.template import Template
from homeassistant.helpers.script import Script
from homeassistant.helpers.restore_state import RestoredExtraData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from . import get_entity_configs
from . import boiler_control as bc
from . import setpoint_compensation as sc
from .recorder_policy import RECORDER_EXCLUDED_ATTRIBUTES
from .climate_options import migrate_legacy_climate_attributes
from .const import *
from .entity import VirtualEntity, nearest_step_value, number_float, virtual_schema
from .temperature_compat import native_temperature_mixin, temperature_attribute

_LOGGER = logging.getLogger(__name__)

DEPENDENCIES = [COMPONENT_DOMAIN]

CONF_CURRENT_HUMIDITY = "current_humidity"
CONF_CURRENT_TEMPERATURE = "current_temperature"
CONF_FAN_MODE = "fan_mode"
CONF_FAN_MODES = "fan_modes"
CONF_HVAC_ACTION = "hvac_action"
CONF_HVAC_MODES = "hvac_modes"
CONF_MAX_HUMIDITY = "max_humidity"
CONF_MAX_TEMP = "max_temp"
CONF_MIN_HUMIDITY = "min_humidity"
CONF_MIN_TEMP = "min_temp"
CONF_PRESET_MODE = "preset_mode"
CONF_PRESET_MODES = "preset_modes"
CONF_SWING_MODE = "swing_mode"
CONF_SWING_MODES = "swing_modes"
CONF_SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
CONF_SWING_HORIZONTAL_MODES = "swing_horizontal_modes"
CONF_TARGET_HUMIDITY = "target_humidity"
CONF_TARGET_HUMIDITY_STEP = "target_humidity_step"
CONF_TARGET_TEMPERATURE = "target_temperature"
CONF_TARGET_TEMPERATURE_HIGH = "target_temperature_high"
CONF_TARGET_TEMPERATURE_LOW = "target_temperature_low"
CONF_TARGET_TEMPERATURE_STEP = "target_temperature_step"
CONF_TEMPERATURE_UNIT = "temperature_unit"

ATTR_TARGET_TEMPERATURE_HIGH = "target_temp_high"
ATTR_TARGET_TEMPERATURE_LOW = "target_temp_low"

DEFAULT_CLIMATE_VALUE = "off"
DEFAULT_HVAC_MODES = [
    HVACMode.OFF,
    HVACMode.HEAT,
    HVACMode.COOL,
    HVACMode.HEAT_COOL,
    HVACMode.AUTO,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
]


def _as_hvac_mode(value) -> HVACMode:
    if isinstance(value, HVACMode):
        return value
    return HVACMode(str(value).strip().lower())


def _safe_hvac_mode(value) -> HVACMode | None:
    """Parse a restored HVAC mode without failing entity setup."""
    try:
        return _as_hvac_mode(value)
    except (TypeError, ValueError):
        return None


def _rendered_hvac_modes(value):
    """Extract HVAC modes from native lists or rendered source state objects."""
    if isinstance(value, str) and value.strip().startswith("["):
        # HA source attributes can contain StrEnum members. Jinja prints their
        # repr inside lists, which HA's result parser cannot turn into a list.
        # Parse the complete result so invalid or duplicate members still reach
        # the normal HVAC validation instead of silently being dropped.
        rendered = re.sub(
            r"<HVACMode\.[A-Z_]+:\s*(['\"])([a-z_]+)\1>",
            lambda match: repr(match.group(2)),
            value.strip(),
        )
        try:
            parsed = ast.literal_eval(rendered)
        except (SyntaxError, ValueError):
            pass
        else:
            if isinstance(parsed, list):
                value = parsed
    attributes = getattr(value, "attributes", None)
    if isinstance(attributes, Mapping):
        return attributes.get(CONF_HVAC_MODES)
    if isinstance(value, Mapping) and CONF_HVAC_MODES in value:
        return value.get(CONF_HVAC_MODES)
    if isinstance(value, str) and "TemplateState(" in value:
        match = re.search(r"(?:^|[; ])hvac_modes=\[(.*?)\](?:,| @)", value)
        if match:
            rendered_modes = match.group(1)
            enum_modes = re.findall(
                r"<HVACMode\.[A-Z_]+:\s*['\"]([^'\"]+)['\"]>",
                rendered_modes,
            )
            if enum_modes:
                return enum_modes
            try:
                parsed_modes = ast.literal_eval(f"[{rendered_modes}]")
            except (SyntaxError, ValueError):
                pass
            else:
                if isinstance(parsed_modes, list):
                    return parsed_modes
    if not isinstance(value, (list, tuple)):
        return value

    modes = []
    for item in value:
        item_attributes = getattr(item, "attributes", None)
        if isinstance(item_attributes, Mapping):
            item = item_attributes.get(CONF_HVAC_MODES)
        elif isinstance(item, Mapping) and CONF_HVAC_MODES in item:
            item = item.get(CONF_HVAC_MODES)
        if isinstance(item, (list, tuple)):
            modes.extend(mode for mode in item if mode not in modes)
        else:
            modes.append(item)
    return modes


def _as_hvac_action(value) -> HVACAction | None:
    if value is None:
        return None
    if isinstance(value, HVACAction):
        return value
    try:
        return HVACAction(str(value).strip().lower())
    except (TypeError, ValueError):
        return None


def _finite_float(value, default: float) -> float:
    """Return a finite configured number or a compatibility default."""
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _finite_step(value, default: float | None = None) -> float | None:
    """Return a positive finite step, falling back for damaged stored data."""
    if value is None:
        return default
    result = _finite_float(value, default if default is not None else 0)
    return result if result > 0 else default


def _valid_mode_choice(restored, configured, available_modes):
    """Choose a current mode without resurrecting removed stored options."""
    if not available_modes:
        return None
    if restored in available_modes:
        return restored
    if configured in available_modes:
        return configured
    return available_modes[0]


BASE_SCHEMA = virtual_schema(
    DEFAULT_CLIMATE_VALUE,
    {
        vol.Optional(bc.ENABLED, default=False): cv.boolean,
        **{vol.Optional(key, default=bc.FLOOR_DEFAULTS[key]): vol.All(
            vol.Coerce(float), vol.Range(min=limits[0], max=limits[1]))
           for key, limits in bc.FLOOR_BOUNDS.items()},
        vol.Optional("floor_compensation_enabled", default=False): cv.boolean,
        vol.Optional(sc.ENABLED, default=False): cv.boolean,
        **{vol.Optional(key, default=sc.DEFAULTS[key]): vol.All(
            vol.Coerce(float), vol.Range(min=limits[0], max=limits[1]))
           for key, limits in sc.BOUNDS.items()},
        vol.Optional("cycle_mode_writes", default=False): cv.boolean,
        vol.Optional("outdoor_temperature_entity_id", default=""): cv.string,
        vol.Optional("room_aggregation", default="average"): vol.In(["average", "coldest", "weighted"]),
        vol.Optional("room_weights", default={}): {cv.entity_id: vol.All(vol.Coerce(float), vol.Range(min=0, max=100))},
        vol.Optional(bc.FORMULA, default=bc.DEFAULT_FORMULA): cv.string,
        # Missing values are legacy configurations that historically always
        # applied the room-to-water curve. Preserve that behavior on reload.
        vol.Optional(bc.CALIBRATION_ENABLED, default=True): cv.boolean,
        vol.Optional(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE): cv.string,
        # This UI-only setting records the sensors selected for a boiler's
        # room temperature. The config flow turns them into
        # ``current_temperature`` and template sources, but retains the IDs
        # so an existing entity can be edited without losing the selection.
        # ``ensure_list`` also migrates the legacy single-string value.
        vol.Optional(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID): vol.All(
            cv.ensure_list, [cv.entity_id]
        ),
        vol.Optional(CONF_CURRENT_HUMIDITY): number_float,
        vol.Optional(CONF_CURRENT_TEMPERATURE): number_float,
        vol.Optional(CONF_FAN_MODE): cv.string,
        vol.Optional(CONF_FAN_MODES, default=list): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_HVAC_ACTION): cv.string,
        vol.Optional(CONF_HVAC_MODES, default=lambda: DEFAULT_HVAC_MODES): vol.All(
            cv.ensure_list, [_as_hvac_mode]
        ),
        vol.Optional(CONF_MAX_HUMIDITY, default=99): number_float,
        vol.Optional(CONF_MAX_TEMP, default=35): number_float,
        vol.Optional(CONF_MIN_HUMIDITY, default=30): number_float,
        vol.Optional(CONF_MIN_TEMP, default=7): number_float,
        vol.Optional(CONF_PRESET_MODE): cv.string,
        vol.Optional(CONF_PRESET_MODES, default=list): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_SWING_MODE): cv.string,
        vol.Optional(CONF_SWING_MODES, default=list): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_SWING_HORIZONTAL_MODE): cv.string,
        vol.Optional(CONF_SWING_HORIZONTAL_MODES, default=list): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_TARGET_HUMIDITY): number_float,
        vol.Optional(CONF_TARGET_HUMIDITY_STEP): number_float,
        vol.Optional(CONF_TARGET_TEMPERATURE): number_float,
        vol.Optional(CONF_TARGET_TEMPERATURE_HIGH): number_float,
        vol.Optional(CONF_TARGET_TEMPERATURE_LOW): number_float,
        vol.Optional(
            CONF_TARGET_TEMPERATURE_STEP, default=1
        ): number_float,
        vol.Optional(
            CONF_TEMPERATURE_UNIT, default=UnitOfTemperature.CELSIUS
        ): cv.string,
    },
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(BASE_SCHEMA)
CLIMATE_SCHEMA = vol.Schema(BASE_SCHEMA)


def normalize_domain_options(config):
    """Promote legacy attributes before persisted-data validation."""
    return migrate_legacy_climate_attributes(config)


def validate_domain_options(config) -> None:
    """Validate mode relationships submitted through the config flow."""
    if config.get(sc.ENABLED):
        sources = config.get(CONF_SOURCE_ENTITIES, [])
        if (
            config.get(bc.ENABLED)
            or len([source for source in sources if source.startswith("climate.")]) != 1
            or not config.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
        ):
            raise vol.Invalid(
                "Setpoint compensation requires one climate source and room sensors"
            )
    if config.get(bc.ENABLED):
        sources = config.get(CONF_SOURCE_ENTITIES, [])
        if (
            len([source for source in sources if source.startswith("climate.")]) != 1
            or not config.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
            or (
                config.get(bc.CALIBRATION_ENABLED)
                and not config.get(CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE)
            )
            or config.get(CONF_TEMPERATURE_UNIT) != UnitOfTemperature.CELSIUS
        ):
            raise vol.Invalid("Dynamic boiler control requires one boiler, room sensors, and Celsius")
        cv.template(config[bc.FORMULA])
    native_templates = config.get(CONF_NATIVE_TEMPLATES, {})
    native_fields = (
        {
            str(name)
            for name, template in native_templates.items()
            if isinstance(template, str) and template.strip()
        }
        if isinstance(native_templates, Mapping)
        else set()
    )

    def is_dynamic(*fields: str) -> bool:
        """Return whether a native Jinja field supersedes static fallback data."""
        return any(field in native_fields for field in fields)

    for field_name in (
        CONF_HVAC_MODES,
        CONF_FAN_MODES,
        CONF_PRESET_MODES,
        CONF_SWING_MODES,
        CONF_SWING_HORIZONTAL_MODES,
    ):
        if is_dynamic(field_name):
            continue
        modes = config.get(field_name, [])
        if any(not str(mode).strip() for mode in modes):
            raise vol.Invalid(f"{field_name} cannot contain empty modes")
        if len(set(modes)) != len(modes):
            raise vol.Invalid(f"{field_name} cannot contain duplicate modes")

    hvac_modes = config.get(CONF_HVAC_MODES, [])
    if not is_dynamic(CONF_HVAC_MODES) and not hvac_modes:
        raise vol.Invalid("At least one HVAC mode is required")
    initial_mode = _safe_hvac_mode(config.get(CONF_INITIAL_VALUE))
    if initial_mode is None:
        raise vol.Invalid("Initial value must be a valid HVAC mode")
    if not is_dynamic(CONF_HVAC_MODES, "hvac_mode") and initial_mode not in hvac_modes:
        raise vol.Invalid("Initial value must be included in HVAC modes")

    for current_field, modes_field in (
        (CONF_FAN_MODE, CONF_FAN_MODES),
        (CONF_PRESET_MODE, CONF_PRESET_MODES),
        (CONF_SWING_MODE, CONF_SWING_MODES),
        (CONF_SWING_HORIZONTAL_MODE, CONF_SWING_HORIZONTAL_MODES),
    ):
        if is_dynamic(current_field, modes_field):
            continue
        current_mode = config.get(current_field)
        if current_mode is not None and current_mode not in config.get(modes_field, []):
            raise vol.Invalid(f"{current_field} must be included in {modes_field}")

    action = config.get(CONF_HVAC_ACTION)
    if not is_dynamic(CONF_HVAC_ACTION) and action is not None and _as_hvac_action(action) is None:
        raise vol.Invalid("hvac_action is invalid")
    if not is_dynamic(CONF_TEMPERATURE_UNIT) and config.get(CONF_TEMPERATURE_UNIT) not in {
        UnitOfTemperature.CELSIUS,
        UnitOfTemperature.FAHRENHEIT,
        UnitOfTemperature.KELVIN,
    }:
        raise vol.Invalid("temperature_unit is invalid")

    min_temp = _finite_float(config.get(CONF_MIN_TEMP), float("nan"))
    max_temp = _finite_float(config.get(CONF_MAX_TEMP), float("nan"))
    min_humidity = _finite_float(config.get(CONF_MIN_HUMIDITY), float("nan"))
    max_humidity = _finite_float(config.get(CONF_MAX_HUMIDITY), float("nan"))
    if not is_dynamic(CONF_MIN_TEMP, CONF_MAX_TEMP) and not all(
        math.isfinite(value)
        for value in (min_temp, max_temp)
    ):
        raise vol.Invalid("temperature ranges must be finite")
    if not is_dynamic(CONF_MIN_HUMIDITY, CONF_MAX_HUMIDITY) and not all(
        math.isfinite(value) for value in (min_humidity, max_humidity)
    ):
        raise vol.Invalid("humidity ranges must be finite")
    if not is_dynamic(CONF_MIN_TEMP, CONF_MAX_TEMP) and min_temp > max_temp:
        raise vol.Invalid("temperature minimum cannot exceed maximum")
    if (
        not is_dynamic(CONF_MIN_HUMIDITY, CONF_MAX_HUMIDITY)
        and min_humidity > max_humidity
    ):
        raise vol.Invalid("humidity minimum cannot exceed maximum")

    if CONF_CURRENT_TEMPERATURE in config and not is_dynamic(CONF_CURRENT_TEMPERATURE):
        if bc.finite(config[CONF_CURRENT_TEMPERATURE]) is None:
            raise vol.Invalid("current_temperature must be finite")
    for field_name in (
        CONF_TARGET_TEMPERATURE,
        CONF_TARGET_TEMPERATURE_HIGH,
        CONF_TARGET_TEMPERATURE_LOW,
    ):
        if (
            field_name in config
            and not is_dynamic(field_name, CONF_MIN_TEMP, CONF_MAX_TEMP)
            and not min_temp <= float(config[field_name]) <= max_temp
        ):
            raise vol.Invalid(f"{field_name} must be within the temperature range")
    # A current humidity is an observation, not a setpoint.  Keep the full
    # physical percentage range visible even when the appliance only accepts a
    # narrower target range (for example, a dehumidifier limited to 35–70%).
    # Otherwise the virtual entity masks the very low/high readings that an
    # automation needs in order to decide whether to humidify or dehumidify.
    for field_name in (CONF_CURRENT_HUMIDITY, CONF_TARGET_HUMIDITY):
        lower, upper = (
            (0, 100)
            if field_name == CONF_CURRENT_HUMIDITY
            else (min_humidity, max_humidity)
        )
        if (
            field_name in config
            and not is_dynamic(field_name)
            and (
                field_name == CONF_CURRENT_HUMIDITY
                or not is_dynamic(CONF_MIN_HUMIDITY, CONF_MAX_HUMIDITY)
            )
            and not lower <= float(config[field_name]) <= upper
        ):
            raise vol.Invalid(f"{field_name} must be within the humidity range")
    low = config.get(CONF_TARGET_TEMPERATURE_LOW)
    high = config.get(CONF_TARGET_TEMPERATURE_HIGH)
    if (
        not is_dynamic(
            CONF_TARGET_TEMPERATURE_LOW,
            CONF_TARGET_TEMPERATURE_HIGH,
        )
        and low is not None
        and high is not None
        and float(low) > float(high)
    ):
        raise vol.Invalid("target temperature low cannot exceed high")
    for field_name in (CONF_TARGET_TEMPERATURE_STEP, CONF_TARGET_HUMIDITY_STEP):
        if (
            field_name in config
            and not is_dynamic(field_name)
            and _finite_step(config[field_name]) is None
        ):
            raise vol.Invalid(f"{field_name} must be positive")


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    _discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Ignore platform setup; Virtual Layer entities are config-entry only."""
    _LOGGER.debug("ignoring platform setup")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: Callable[[list], None],
) -> None:
    _LOGGER.debug("setting up the entries...")
    entities = []
    for entity in get_entity_configs(
        hass, entry.data[ATTR_GROUP_NAME], PLATFORM_DOMAIN
    ):
        entities.append(
            VirtualClimate(
                CLIMATE_SCHEMA(
                    migrate_legacy_climate_attributes(entity),
                ),
                False,
            )
        )
    async_add_entities(entities)


class VirtualClimate(VirtualEntity, native_temperature_mixin(ClimateEntity), ClimateEntity):
    """Representation of a virtual climate device."""

    _native_attribute_name = staticmethod(temperature_attribute)

    # Provide a stable translation namespace for source-derived preset values.
    # Home Assistant resolves attribute-state translations from the virtual
    # entity's own platform, so source integration translations are otherwise
    # not considered after a climate entity is mirrored.
    _attr_translation_key = "virtual"
    # The compensation offset/setpoint change with every room reading; they are
    # live diagnostics, not history worth a Recorder attributes row each time.
    _unrecorded_attributes = RECORDER_EXCLUDED_ATTRIBUTES | frozenset({
        "compensation_offset", "compensation_setpoint",
    })

    def __init__(self, config, old_style: bool):
        super().__init__(config, PLATFORM_DOMAIN, old_style)

        self._boiler_dynamic = config.get(bc.ENABLED, False)
        self._boiler_history = bc.ThermalHistory()
        self._floor = bc.FloorControl()
        self._floor_mode_off = False
        # User heating intent, separate from automatic floor cycle writes that
        # the generated HVAC template mirrors back into this entity.
        self._floor_heat_intent = False
        self._boiler_restored_history = {}
        self._last_non_off_mode = None
        self._boiler_lock = asyncio.Lock()
        self._boiler_last_attempt = None
        self._boiler_status = "waiting_for_room_target"
        self._boiler_script = None
        self._boiler_stopping = False
        self._boiler_room_target = None
        self._boiler_room_sources = ()
        if self._boiler_dynamic:
            for name in (CONF_TARGET_TEMPERATURE, "temperature", CONF_TARGET_TEMPERATURE_HIGH, CONF_TARGET_TEMPERATURE_LOW):
                self._native_templates.pop(name, None)
        self._compensation_options = sc.options(config)
        self._compensation = bool(
            self._compensation_options[sc.ENABLED]
            and not self._boiler_dynamic
            and config.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID)
        )
        self._compensator = sc.SetpointCompensator()
        self._compensation_status = "waiting_for_room_target"
        self._compensation_offset = None
        self._compensation_setpoint = None
        self._compensation_lock = asyncio.Lock()
        if self._compensation:
            # The virtual target is the user's room target; the unit receives
            # a corrected setpoint, which must not be mirrored back here.
            for name in (CONF_TARGET_TEMPERATURE, "temperature"):
                self._native_templates.pop(name, None)

        self._attr_hvac_modes = config.get(CONF_HVAC_MODES)
        self._attr_min_temp = _finite_float(config.get(CONF_MIN_TEMP), 7)
        self._attr_max_temp = _finite_float(config.get(CONF_MAX_TEMP), 35)
        if self._attr_min_temp > self._attr_max_temp:
            self._attr_min_temp, self._attr_max_temp = (
                self._attr_max_temp,
                self._attr_min_temp,
            )
        self._attr_min_humidity = _finite_float(config.get(CONF_MIN_HUMIDITY), 30)
        self._attr_max_humidity = _finite_float(config.get(CONF_MAX_HUMIDITY), 99)
        if self._attr_min_humidity > self._attr_max_humidity:
            self._attr_min_humidity, self._attr_max_humidity = (
                self._attr_max_humidity,
                self._attr_min_humidity,
            )
        # Virtual Layer climate controls intentionally use whole-degree room
        # targets. This also repairs legacy/source-derived half-degree steps.
        self._attr_target_temperature_step = 1.0
        self._attr_target_humidity_step = _finite_step(
            config.get(CONF_TARGET_HUMIDITY_STEP),
        )
        self._attr_native_target_temperature = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE),
        )
        self._attr_native_target_temperature_high = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE_HIGH),
        )
        self._attr_native_target_temperature_low = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE_LOW),
        )
        self._attr_target_humidity = self._bounded_humidity(
            config.get(CONF_TARGET_HUMIDITY),
        )
        self._attr_native_temperature_unit = config.get(CONF_TEMPERATURE_UNIT)
        self._attr_fan_modes = config.get(CONF_FAN_MODES)
        self._attr_preset_modes = config.get(CONF_PRESET_MODES)
        self._attr_swing_modes = config.get(CONF_SWING_MODES)
        self._attr_swing_horizontal_modes = config.get(CONF_SWING_HORIZONTAL_MODES)

        self._attr_supported_features = ClimateEntityFeature(0)
        self._refresh_supported_features()
        self._enable_turn_on_off_backwards_compatibility = False

    def _refresh_supported_features(self) -> None:
        """Recalculate features after static or templated capabilities change."""
        def has_dynamic_native_template(*names: str) -> bool:
            """Avoid advertising a command when its active source has no value."""
            return any(name in self._native_templates for name in names)

        features = ClimateEntityFeature(0)
        if any(mode != HVACMode.OFF for mode in self._attr_hvac_modes):
            features |= ClimateEntityFeature.TURN_ON
        if HVACMode.OFF in self._attr_hvac_modes:
            features |= ClimateEntityFeature.TURN_OFF
        target_humidity = self._attr_target_humidity
        target_temperature = self._attr_native_target_temperature
        target_temperature_high = self._attr_native_target_temperature_high
        target_temperature_low = self._attr_native_target_temperature_low
        if target_humidity is not None or (
            "set_humidity" in self._command_actions
            and not has_dynamic_native_template(CONF_TARGET_HUMIDITY)
        ):
            features |= ClimateEntityFeature.TARGET_HUMIDITY
        if not self._boiler_dynamic and target_temperature_high is not None and target_temperature_low is not None:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        if (
            self._boiler_dynamic or target_temperature is not None
            or (
                "set_temperature" in self._command_actions
                and target_temperature_high is None
                and target_temperature_low is None
                and not has_dynamic_native_template(
                    CONF_TARGET_TEMPERATURE,
                    CONF_TARGET_TEMPERATURE_HIGH,
                    CONF_TARGET_TEMPERATURE_LOW,
                )
            )
        ):
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self._attr_fan_modes or (
            "set_fan_mode" in self._command_actions
            and not has_dynamic_native_template(CONF_FAN_MODES)
        ):
            features |= ClimateEntityFeature.FAN_MODE
        if self._attr_preset_modes or (
            "set_preset_mode" in self._command_actions
            and not has_dynamic_native_template(CONF_PRESET_MODES)
        ):
            features |= ClimateEntityFeature.PRESET_MODE
        if self._attr_swing_modes or (
            "set_swing_mode" in self._command_actions
            and not has_dynamic_native_template(CONF_SWING_MODES)
        ):
            features |= ClimateEntityFeature.SWING_MODE
        if (
            self._attr_swing_horizontal_modes
            or (
                "set_swing_horizontal_mode" in self._command_actions
                and not has_dynamic_native_template(CONF_SWING_HORIZONTAL_MODES)
            )
        ):
            features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
        self._attr_supported_features = features

    def _preserve_optimistic_command_state(self, command, args, kwargs) -> bool:
        """Keep an off request responsive until a slow source reports back."""
        if command == "turn_off":
            return True
        if command == "set_hvac_mode":
            mode = args[0] if args else kwargs.get("hvac_mode")
            return _as_hvac_mode(mode) == HVACMode.OFF
        if command == "set_temperature" and ATTR_HVAC_MODE in kwargs:
            return _as_hvac_mode(kwargs.get(ATTR_HVAC_MODE)) == HVACMode.OFF
        return False

    def _create_state(self, config):
        super()._create_state(config)
        configured_mode = _safe_hvac_mode(config.get(CONF_INITIAL_VALUE))
        self._attr_hvac_mode = (
            configured_mode
            if configured_mode in self._attr_hvac_modes
            else self._default_hvac_mode()
        )
        self._attr_hvac_action = _as_hvac_action(config.get(CONF_HVAC_ACTION))
        if self._attr_hvac_mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        self._attr_native_current_temperature = self._measured_temperature(
            config.get(CONF_CURRENT_TEMPERATURE),
        )
        self._attr_native_target_temperature = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE)
        )
        self._attr_native_target_temperature_high = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE_HIGH)
        )
        self._attr_native_target_temperature_low = self._bounded_temperature(
            config.get(CONF_TARGET_TEMPERATURE_LOW)
        )
        self._attr_current_humidity = self._bounded_humidity(
            config.get(CONF_CURRENT_HUMIDITY), measured=True
        )
        self._attr_target_humidity = self._bounded_humidity(
            config.get(CONF_TARGET_HUMIDITY),
        )
        self._attr_fan_mode = _valid_mode_choice(
            None, config.get(CONF_FAN_MODE), self._attr_fan_modes
        )
        self._attr_preset_mode = _valid_mode_choice(
            None, config.get(CONF_PRESET_MODE), self._attr_preset_modes
        )
        self._attr_swing_mode = _valid_mode_choice(
            None, config.get(CONF_SWING_MODE), self._attr_swing_modes
        )
        self._attr_swing_horizontal_mode = _valid_mode_choice(
            None,
            config.get(CONF_SWING_HORIZONTAL_MODE),
            self._attr_swing_horizontal_modes,
        )
        self._refresh_supported_features()

    async def async_added_to_hass(self):
        if self._boiler_dynamic and self._persistent:
            if extra := await self.async_get_last_extra_data():
                self._boiler_restored_history = extra.as_dict()
        if self._compensation and self._persistent:
            if extra := await self.async_get_last_extra_data():
                self._compensator.restore(extra.as_dict().get("setpoint_compensation"))
        await super().async_added_to_hass()
        if self._compensation:
            self._refresh_remove_listeners.append(
                async_track_time_interval(
                    self.hass, self._async_compensation_tick, timedelta(seconds=sc.INTERVAL)
                )
            )
        if self._boiler_dynamic:
            self._refresh_remove_listeners.append(
                async_track_time_interval(
                    self.hass, self._async_boiler_tick, timedelta(seconds=bc.INTERVAL)
                )
            )

    async def async_will_remove_from_hass(self):
        self._boiler_stopping = True
        if self._boiler_script:
            await self._boiler_script.async_stop()
        await super().async_will_remove_from_hass()

    async def _async_run_command_action(self, command, method, args, kwargs):
        if (
            self._compensation
            and command == "set_temperature"
            and ATTR_TEMPERATURE in kwargs
        ):
            target = self._validate_temperature(kwargs[ATTR_TEMPERATURE])
            if ATTR_HVAC_MODE in kwargs:
                if _as_hvac_mode(kwargs[ATTR_HVAC_MODE]) not in self.hvac_modes:
                    raise ValueError("Unsupported HVAC mode")
                await self.async_set_hvac_mode(kwargs[ATTR_HVAC_MODE])
            # Write the corrected setpoint first; a failure leaves the
            # virtual target unchanged, like any failed command action.
            async with self._compensation_lock:
                await self._async_compensation_update(
                    dt_util.utcnow().timestamp(), target=target, forced=True,
                )
            return True
        if self._boiler_dynamic and command == "set_temperature":
            if any(
                key in kwargs
                for key in (ATTR_TARGET_TEMPERATURE_HIGH, ATTR_TARGET_TEMPERATURE_LOW)
            ):
                raise ValueError("Dynamic boiler control uses a single room target")
            target = self._boiler_room_target
            if ATTR_TEMPERATURE in kwargs:
                target = self._validate_temperature(kwargs[ATTR_TEMPERATURE])
            if ATTR_HVAC_MODE in kwargs:
                if _as_hvac_mode(kwargs[ATTR_HVAC_MODE]) not in self.hvac_modes:
                    raise ValueError("Unsupported HVAC mode")
                await self.async_set_hvac_mode(kwargs[ATTR_HVAC_MODE])
            self._boiler_room_target = target
            # The periodic controller owns water writes; never send the room
            # request through the old one-shot calibration as well.
            return True
        return await super()._async_run_command_action(command, method, args, kwargs)

    def _room_temperature_celsius(self):
        """Average the configured room sensors in Celsius (None if none valid)."""
        readings = []
        for sensor_id in self._config.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID, []):
            sensor = self.hass.states.get(sensor_id)
            if sensor is None:
                continue
            unit = sensor.attributes.get("unit_of_measurement") or UnitOfTemperature.CELSIUS
            if unit not in (
                UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.KELVIN,
            ):
                continue
            value = bc.finite(sensor.state)
            if value is None:
                continue
            value = bc.finite(TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS))
            # Reject physically implausible room readings (sensor faults).
            if value is not None and -30 <= value <= 60:
                readings.append(value)
        return sum(readings) / len(readings) if readings else None

    async def _async_compensation_tick(self, now):
        if self._compensation_lock.locked():
            return
        async with self._compensation_lock:
            previous = self.state_attributes
            try:
                await self._async_compensation_update(now.timestamp())
            except (HomeAssistantError, ValueError, TypeError, OverflowError) as err:
                _LOGGER.debug("Setpoint compensation for %s failed: %s", self.entity_id, err)
                self._compensation_status = "control_error"
            if self.hass is not None and previous != self.state_attributes:
                self.async_write_ha_state()

    async def _async_compensation_update(self, timestamp, *, target=None, forced=False):
        """Correct the unit's setpoint so the room sensors reach the target."""
        sources = [s for s in self._source_entities if s.startswith("climate.")]
        if len(sources) != 1:
            self._compensation_status = "invalid_configuration"
            return
        source = self.hass.states.get(sources[0])
        if source is None or source.state in ("unknown", "unavailable"):
            self._compensation_status = "source_unavailable"
            if forced:
                raise HomeAssistantError(f"{sources[0]} is unavailable")
            return
        unit = self.hass.config.units.temperature_unit
        native_unit = self._attr_native_temperature_unit or unit

        def celsius(value, from_unit=unit):
            value = bc.finite(value)
            return None if value is None else bc.finite(
                TemperatureConverter.convert(value, from_unit, UnitOfTemperature.CELSIUS)
            )

        minimum = celsius(source.attributes.get("min_temp"))
        maximum = celsius(source.attributes.get("max_temp"))
        current = celsius(source.attributes.get("temperature"))
        raw_step = bc.finite(source.attributes.get("target_temp_step"))
        step = (
            raw_step * (5 / 9 if unit == UnitOfTemperature.FAHRENHEIT else 1)
            if raw_step and raw_step > 0 else 0.5
        )
        if target is None:
            adopted = self._compensator.external_target(current, step, timestamp)
            if adopted is not None:
                # The unit's own remote/app changed its setpoint: treat that as
                # a new room request instead of fighting it.
                self._attr_native_target_temperature = self._bounded_temperature(
                    TemperatureConverter.convert(
                        round(adopted), UnitOfTemperature.CELSIUS, native_unit,
                    )
                )
                self._compensator.last_setpoint = current
            target = self._attr_native_target_temperature
        target_c = celsius(target, native_unit)
        offset, status = self._compensator.update(
            timestamp, target_c, self._room_temperature_celsius(),
            celsius(source.attributes.get("current_temperature")),
            source.state, self._compensation_options,
        )
        self._compensation_status = status
        if offset is None:
            self._compensation_offset = None
            if forced:
                # Paused (off/fan) or no room reading: pass the request through.
                offset = 0.0
            else:
                return
        else:
            self._compensation_offset = round(offset, 1)
        if minimum is None or maximum is None or minimum > maximum or target_c is None:
            self._compensation_status = "missing_limits"
            if forced:
                raise HomeAssistantError(f"{sources[0]} reports no setpoint limits")
            return
        setpoint = sc.quantize(target_c + offset, minimum, maximum, step)
        self._compensation_setpoint = setpoint
        if not self._compensator.should_write(
            timestamp, setpoint, current, step, self._compensation_options, forced=forced,
        ):
            if current is not None and abs(setpoint - current) < max(step, 0.1) - 1e-9:
                self._compensation_status = "holding"
            else:
                self._compensation_status = "rate_limited"
            return
        await self.hass.services.async_call(
            "climate", "set_temperature",
            {
                ATTR_ENTITY_ID: sources[0],
                ATTR_TEMPERATURE: TemperatureConverter.convert(
                    setpoint, UnitOfTemperature.CELSIUS, unit,
                ),
            },
            blocking=True, context=self._context,
        )
        self._compensator.last_setpoint = setpoint
        self._compensator.last_write = timestamp
        self._compensation_status = "adjusted"

    async def _async_boiler_tick(self, now):
        if self._boiler_stopping or self._boiler_lock.locked():
            return
        async with self._boiler_lock:
            previous = (self.state, self.available, self.state_attributes)
            try:
                await self._async_boiler_update(now.timestamp())
            except (HomeAssistantError, ValueError, TypeError, OverflowError):
                self._boiler_status = "control_error"
            if not self._boiler_stopping and previous != (
                self.state, self.available, self.state_attributes
            ):
                self.async_write_ha_state()

    async def _async_boiler_update(self, timestamp):
        sources = [s for s in self._source_entities if s.startswith("climate.")]
        if (
            len(sources) != 1
            or self._attr_native_temperature_unit != UnitOfTemperature.CELSIUS
        ):
            self._boiler_status = "invalid_configuration"
            return
        source = self.hass.states.get(sources[0])
        usable = source is not None and source.state not in ("unknown", "unavailable")
        unit = self.hass.config.units.temperature_unit

        def celsius(value, source_unit=unit):
            value = bc.finite(value)
            return (
                None
                if value is None
                else bc.finite(TemperatureConverter.convert(
                    value, source_unit, UnitOfTemperature.CELSIUS
                ))
            )

        readings = []
        room_sources = []
        for sensor_id in self._config.get(CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID, []):
            sensor = self.hass.states.get(sensor_id)
            if sensor is not None:
                sensor_unit = sensor.attributes.get("unit_of_measurement") or UnitOfTemperature.CELSIUS
                if sensor_unit not in (
                    UnitOfTemperature.CELSIUS,
                    UnitOfTemperature.FAHRENHEIT,
                    UnitOfTemperature.KELVIN,
                ):
                    continue
                reading = celsius(sensor.state, sensor_unit)
                if reading is not None:
                    readings.append(reading)
                    room_sources.append(sensor_id)
        if tuple(room_sources) != self._boiler_room_sources:
            self._boiler_history.samples.clear()
            self._boiler_room_sources = tuple(room_sources)
        floor_enabled = self._config.get("floor_compensation_enabled", False)
        room = bc.aggregate_rooms(zip(room_sources, readings),
            self._config.get("room_aggregation", "average") if floor_enabled else "average",
            self._config.get("room_weights"))
        water = (
            celsius(source.attributes.get("current_temperature")) if usable else None
        )
        heating = usable and (source.state == "heat" or (
            floor_enabled and self._config.get("cycle_mode_writes")
            and self._floor_mode_off and source.state == "off"
        )) and (
            self.hvac_mode == HVACMode.HEAT
            or (self._floor_mode_off and self._floor_heat_intent)
        )
        actual_heating = heating and source.state == "heat" and (
            source.attributes.get("hvac_action") == "heating"
            or (source.attributes.get("hvac_action") is None
                and water is not None
                and (evidence := celsius(source.attributes.get(
                    "return_temperature", source.attributes.get("temperature")))) is not None
                and water > evidence + 0.5)
        )
        variables = self._boiler_history.observe(timestamp, room, water, actual_heating)
        if (
            not heating
            or room is None
            or water is None
            or self._boiler_room_target is None
            or not self.available
        ):
            self._boiler_status = "paused" if not heating else "missing_input"
            return
        minimum = celsius(source.attributes.get("min_temp"))
        maximum = celsius(source.attributes.get("max_temp"))
        current_target = celsius(source.attributes.get("temperature"))
        if (
            minimum is None
            or maximum is None
            or minimum > maximum
            or current_target is None
        ):
            self._boiler_status = "missing_limits"
            return
        variables.update(
            {
                "temperature": self._boiler_room_target,
                "room_temperature": room,
                "boiler_water_temperature": water,
                "this": self.hass.states.get(self.entity_id),
                "entity_id": self.entity_id,
                "command_data": {"temperature": self._boiler_room_target},
            }
        )
        base = self._boiler_room_target
        if floor_enabled:
            projected, effective = self._floor.observe(timestamp, room,
                self._boiler_room_target, variables["room_temperature_rate"], self._config)
            variables.update(projected_room_temperature=projected, temperature=effective)
            self._floor_projection = projected
            outdoor = self.hass.states.get(self._config.get("outdoor_temperature_entity_id", ""))
            if outdoor is not None and outdoor.domain == "weather":
                # Weather entities keep the temperature in an attribute.
                outdoor_value = celsius(
                    outdoor.attributes.get("temperature"),
                    outdoor.attributes.get("temperature_unit", unit),
                )
            else:
                outdoor_value = (celsius(outdoor.state, outdoor.attributes.get("unit_of_measurement", unit))
                                 if outdoor is not None else None)
            weather = (self._config.get("water_at_0c", 40)
                       - self._config.get("weather_slope", 0.5) * outdoor_value
                       if outdoor_value is not None else None)
            variables.update(outdoor_temperature=outdoor_value, weather_water_temperature=weather)
        if self._config.get(bc.CALIBRATION_ENABLED, True):
            base = Template(
                self._config[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE], self.hass
            ).async_render(variables)
        variables["base_water_temperature"] = bc.finite(base)
        if floor_enabled and variables.get("weather_water_temperature") is not None:
            variables["base_water_temperature"] = variables["weather_water_temperature"]
        if variables["base_water_temperature"] is None:
            raise ValueError("Invalid base calibration")
        target = bc.finite(
            Template(self._config[bc.FORMULA], self.hass).async_render(variables)
        )
        if target is None:
            raise ValueError("Invalid dynamic calibration")
        if floor_enabled:
            if not self._floor.active:
                target = minimum
            elif target > current_target:
                elapsed = timestamp - self._floor.last_write if self._floor.last_write is not None else 60
                target = min(target, current_target + self._config.get("water_ramp_c_per_min", 0.5) * max(0, elapsed) / 60)
        target = max(
            minimum,
            min(maximum, current_target + max(-2, min(2, target - current_target))),
        )
        raw_step = bc.finite(source.attributes.get("target_temp_step"))
        step = (
            raw_step * (5 / 9 if unit == UnitOfTemperature.FAHRENHEIT else 1)
            if raw_step and raw_step > 0
            else 0.5
        )
        target = nearest_step_value(target, minimum, maximum, step)
        if abs(target - current_target) > 2 + 1e-9:
            self._boiler_status = "step_exceeds_change_limit"
            return
        cycle_mode = ("heat" if self._floor.active else "off") if (
            floor_enabled and self._config.get("cycle_mode_writes")) else None
        mode_change = cycle_mode is not None and cycle_mode != source.state
        if abs(target - current_target) < max(0.5, step) - 1e-9 and not mode_change:
            self._boiler_status = "holding"
            return
        if (
            self._boiler_last_attempt is not None
            and timestamp - self._boiler_last_attempt < bc.MIN_COMMAND_INTERVAL
        ):
            self._boiler_status = "rate_limited"
            return
        self._boiler_last_attempt = timestamp
        if floor_enabled:
            self._floor.last_write = timestamp
        self._boiler_script = Script(
            self.hass,
            [
                {
                    "action": "climate.set_temperature",
                    "target": {ATTR_ENTITY_ID: sources[0]},
                    "data": {
                        ATTR_TEMPERATURE: TemperatureConverter.convert(
                            target, UnitOfTemperature.CELSIUS, unit
                        )
                    },
                }
            ],
            f"{self.entity_id} dynamic boiler",
            COMPONENT_DOMAIN,
        )
        await self._boiler_script.async_run(context=self._context or Context())
        if mode_change:
            await self.hass.services.async_call("climate", "set_hvac_mode", {
                ATTR_ENTITY_ID: sources[0], "hvac_mode": cycle_mode,
            }, blocking=True, context=self._context)
            self._floor_mode_off = cycle_mode == "off"
            if self._floor_mode_off:
                # Heating was permitted, so the user wants heat during the pause.
                self._floor_heat_intent = True
        self._boiler_status = "adjusted"

    def _restore_state(self, state, config):
        super()._restore_state(state, config)
        attributes = dict(state.attributes)
        display_unit = (
            self.hass.config.units.temperature_unit if self.hass else self.native_temperature_unit
        )
        for name in {
            CONF_CURRENT_TEMPERATURE, ATTR_TEMPERATURE, CONF_TARGET_TEMPERATURE,
            ATTR_TARGET_TEMPERATURE_HIGH, ATTR_TARGET_TEMPERATURE_LOW,
            CONF_TARGET_TEMPERATURE_HIGH, CONF_TARGET_TEMPERATURE_LOW,
            CONF_MIN_TEMP, CONF_MAX_TEMP,
        }:
            if name in attributes:
                value = self._measured_temperature(attributes[name])
                attributes[name] = None if value is None else TemperatureConverter.convert(
                    value, display_unit, self.native_temperature_unit
                )
        state = SimpleNamespace(state=state.state, attributes=attributes)
        for name in (CONF_MIN_TEMP, CONF_MAX_TEMP):
            if attributes.get(name) is not None:
                setattr(self, f"_attr_{name}", attributes[name])
        if self._attr_min_temp > self._attr_max_temp:
            self._attr_min_temp, self._attr_max_temp = self._attr_max_temp, self._attr_min_temp
        if self._boiler_dynamic:
            target = bc.finite(state.attributes.get("boiler_room_target"))
            self._boiler_room_target = self._bounded_temperature(target)
            history = {**state.attributes, **self._boiler_restored_history}
            self._floor.restore(history.get("floor_control", {}))
            self._floor_mode_off = history.get("floor_mode_off") is True
            self._floor_heat_intent = (
                history.get("floor_heat_intent") is True
                or state.state == HVACMode.HEAT
            )
            accumulation = bc.finite(history.get("boiler_heat_accumulation"))
            timestamp = bc.finite(history.get("boiler_history_timestamp"))
            now = dt_util.utcnow().timestamp()
            if (
                accumulation is not None
                and timestamp is not None
                and 0 <= timestamp <= now
            ):
                self._boiler_history.accumulation = max(
                    0, min(3000, accumulation)
                ) * math.exp(-(now - timestamp) / 1800)
                self._boiler_history.timestamp = now
            self._boiler_last_attempt = now
        restored_mode = _safe_hvac_mode(
            self._restored_state_value(state, config),
        )
        configured_mode = _safe_hvac_mode(config.get(CONF_INITIAL_VALUE))
        self._attr_hvac_mode = (
            restored_mode
            if restored_mode in self._attr_hvac_modes
            else configured_mode
            if configured_mode in self._attr_hvac_modes
            else self._default_hvac_mode()
        )
        self._last_non_off_mode = _safe_hvac_mode(
            state.attributes.get("last_non_off_hvac_mode")
        )
        if self._attr_hvac_mode != HVACMode.OFF:
            self._last_non_off_mode = self._attr_hvac_mode
        self._attr_hvac_action = _as_hvac_action(
            state.attributes.get(CONF_HVAC_ACTION, config.get(CONF_HVAC_ACTION))
        )
        if self._attr_hvac_mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        self._attr_native_current_temperature = self._measured_temperature(
            state.attributes.get(
                CONF_CURRENT_TEMPERATURE,
                config.get(CONF_CURRENT_TEMPERATURE),
            ),
        )
        self._attr_native_target_temperature = self._bounded_temperature(
            state.attributes.get(
                ATTR_TEMPERATURE,
                state.attributes.get(
                    CONF_TARGET_TEMPERATURE,
                    config.get(CONF_TARGET_TEMPERATURE),
                ),
            ),
        )
        self._attr_native_target_temperature_high = self._bounded_temperature(
            state.attributes.get(
                ATTR_TARGET_TEMPERATURE_HIGH,
                state.attributes.get(
                    CONF_TARGET_TEMPERATURE_HIGH,
                    config.get(CONF_TARGET_TEMPERATURE_HIGH),
                ),
            ),
        )
        self._attr_native_target_temperature_low = self._bounded_temperature(
            state.attributes.get(
                ATTR_TARGET_TEMPERATURE_LOW,
                state.attributes.get(
                    CONF_TARGET_TEMPERATURE_LOW,
                    config.get(CONF_TARGET_TEMPERATURE_LOW),
                ),
            ),
        )
        if (self._attr_native_target_temperature_low is not None
                and self._attr_native_target_temperature_high is not None
                and self._attr_native_target_temperature_low > self._attr_native_target_temperature_high):
            self._attr_native_target_temperature_low, self._attr_native_target_temperature_high = (
                self._attr_native_target_temperature_high, self._attr_native_target_temperature_low
            )
        self._attr_current_humidity = self._bounded_humidity(
            state.attributes.get(
                CONF_CURRENT_HUMIDITY,
                config.get(CONF_CURRENT_HUMIDITY),
            ),
            measured=True,
        )
        self._attr_target_humidity = self._bounded_humidity(
            state.attributes.get(
                ATTR_HUMIDITY,
                state.attributes.get(
                    CONF_TARGET_HUMIDITY,
                    config.get(CONF_TARGET_HUMIDITY),
                ),
            ),
        )
        self._attr_fan_mode = _valid_mode_choice(
            state.attributes.get(CONF_FAN_MODE),
            config.get(CONF_FAN_MODE),
            self._attr_fan_modes,
        )
        self._attr_preset_mode = _valid_mode_choice(
            state.attributes.get(CONF_PRESET_MODE),
            config.get(CONF_PRESET_MODE),
            self._attr_preset_modes,
        )
        self._attr_swing_mode = _valid_mode_choice(
            state.attributes.get(CONF_SWING_MODE),
            config.get(CONF_SWING_MODE),
            self._attr_swing_modes,
        )
        self._attr_swing_horizontal_mode = _valid_mode_choice(
            state.attributes.get(CONF_SWING_HORIZONTAL_MODE),
            config.get(CONF_SWING_HORIZONTAL_MODE),
            self._attr_swing_horizontal_modes,
        )
        self._refresh_supported_features()

    def _apply_native_template_value(self, name: str, value) -> bool:
        if self._boiler_dynamic and name in {CONF_TARGET_TEMPERATURE, "temperature", CONF_TARGET_TEMPERATURE_HIGH, CONF_TARGET_TEMPERATURE_LOW}:
            return False
        name = {
            "humidity": CONF_TARGET_HUMIDITY,
            "target_temp_step": CONF_TARGET_TEMPERATURE_STEP,
            "temperature": CONF_TARGET_TEMPERATURE,
        }.get(name, name)
        if name == CONF_TARGET_TEMPERATURE_STEP:
            self._attr_target_temperature_step = 1.0
            return True
        if name == CONF_HVAC_MODES:
            value = _rendered_hvac_modes(value)
            empty_value = value is None or value is False or (
                isinstance(value, str)
                and value.strip().lower()
                in {"", "[]", "none", "unknown", "unavailable"}
            )
            if empty_value or isinstance(value, (list, tuple)) and not value:
                # Legacy generated helpers can temporarily render an empty
                # union while source attributes are unavailable. Keep the last
                # valid modes without producing a persistent warning.
                return False
            if not isinstance(value, (list, tuple)):
                raise ValueError("hvac_modes must render a non-empty list")
            modes = [_as_hvac_mode(mode) for mode in value]
            if any(mode is None for mode in modes) or len(set(modes)) != len(modes):
                raise ValueError("hvac_modes contains invalid or duplicate modes")
            value = modes
        elif name in {
            CONF_FAN_MODES,
            CONF_PRESET_MODES,
            CONF_SWING_MODES,
            CONF_SWING_HORIZONTAL_MODES,
        }:
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"{name} must render a list")
            value = [str(item).strip() for item in value if str(item).strip()]
            if len(set(value)) != len(value):
                raise ValueError(f"{name} contains duplicate modes")
        elif name == "hvac_mode":
            value = _as_hvac_mode(value)
            if value not in self._attr_hvac_modes:
                raise ValueError(f"Unsupported HVAC mode: {value}")
            self._remember_mode(value)
        elif name == CONF_HVAC_ACTION:
            rendered_value = value
            value = _as_hvac_action(value)
            if value is None and rendered_value not in (None, ""):
                raise ValueError("Invalid HVAC action")
        elif name in {
            CONF_FAN_MODE,
            CONF_PRESET_MODE,
            CONF_SWING_MODE,
            CONF_SWING_HORIZONTAL_MODE,
        }:
            value = None if value is None else str(value).strip() or None
        elif name in {
            CONF_CURRENT_TEMPERATURE,
            CONF_TARGET_TEMPERATURE,
            CONF_TARGET_TEMPERATURE_HIGH,
            CONF_TARGET_TEMPERATURE_LOW,
        }:
            if value is None or value == "":
                value = None
            else:
                value = _finite_float(value, float("nan"))
                if not math.isfinite(value):
                    raise ValueError(f"{name} must render a finite number")
                if name != CONF_CURRENT_TEMPERATURE:
                    value = self._bounded_temperature(value)
        elif name in {CONF_CURRENT_HUMIDITY, CONF_TARGET_HUMIDITY}:
            if value is None or value == "":
                value = None
            else:
                value = _finite_float(value, float("nan"))
                if not math.isfinite(value):
                    raise ValueError(f"{name} must render a finite number")
                value = self._bounded_humidity(
                    value, measured=name == CONF_CURRENT_HUMIDITY
                )
        elif name in {
            CONF_MIN_TEMP,
            CONF_MAX_TEMP,
            CONF_MIN_HUMIDITY,
            CONF_MAX_HUMIDITY,
        }:
            value = _finite_float(value, float("nan"))
            if not math.isfinite(value):
                raise ValueError(f"{name} must render a finite number")
            if name in {CONF_MIN_HUMIDITY, CONF_MAX_HUMIDITY}:
                if not 0 <= value <= 100:
                    raise ValueError("Humidity limits must be between 0 and 100")
                if (name == CONF_MIN_HUMIDITY and value > self._attr_max_humidity
                        or name == CONF_MAX_HUMIDITY and value < self._attr_min_humidity):
                    raise ValueError("Humidity minimum cannot exceed maximum")
        elif name in {CONF_TARGET_TEMPERATURE_STEP, CONF_TARGET_HUMIDITY_STEP}:
            value = _finite_step(value)
            if value is None:
                raise ValueError(f"{name} must render a positive number")
        elif name == CONF_TEMPERATURE_UNIT:
            value = str(value).strip()
            if value not in set(UnitOfTemperature):
                raise ValueError("Invalid temperature unit")
        return super()._apply_native_template_value(name, value)

    def _native_templates_applied(self) -> None:
        if self._boiler_dynamic:
            self._attr_native_target_temperature = self._bounded_temperature(self._boiler_room_target)
            self._attr_native_target_temperature_high = None
            self._attr_native_target_temperature_low = None
        if self._attr_min_temp > self._attr_max_temp:
            self._attr_min_temp, self._attr_max_temp = (
                self._attr_max_temp,
                self._attr_min_temp,
            )
        if self._attr_min_humidity > self._attr_max_humidity:
            self._attr_min_humidity, self._attr_max_humidity = (
                self._attr_max_humidity,
                self._attr_min_humidity,
            )
        for attribute in (
            "_attr_native_current_temperature",
            "_attr_native_target_temperature",
            "_attr_native_target_temperature_high",
            "_attr_native_target_temperature_low",
        ):
            if attribute == "_attr_native_current_temperature":
                self._attr_native_current_temperature = self._measured_temperature(
                    self._attr_native_current_temperature
                )
                continue
            setattr(
                self,
                attribute,
                self._bounded_temperature(getattr(self, attribute, None)),
            )
        if self._boiler_dynamic:
            self._boiler_room_target = self._attr_native_target_temperature
        self._attr_current_humidity = self._bounded_humidity(
            self._attr_current_humidity, measured=True
        )
        self._attr_target_humidity = self._bounded_humidity(
            self._attr_target_humidity
        )
        if (
            self._attr_native_target_temperature_low is not None
            and self._attr_native_target_temperature_high is not None
            and self._attr_native_target_temperature_low > self._attr_native_target_temperature_high
        ):
            (
                self._attr_native_target_temperature_low,
                self._attr_native_target_temperature_high,
            ) = (
                self._attr_native_target_temperature_high,
                self._attr_native_target_temperature_low,
            )
        if self._attr_hvac_mode not in self._attr_hvac_modes:
            self._attr_hvac_mode = self._default_hvac_mode()
        for current_name, modes_name in (
            ("_attr_fan_mode", "_attr_fan_modes"),
            ("_attr_preset_mode", "_attr_preset_modes"),
            ("_attr_swing_mode", "_attr_swing_modes"),
            ("_attr_swing_horizontal_mode", "_attr_swing_horizontal_modes"),
        ):
            if getattr(self, current_name, None) not in getattr(self, modes_name, []):
                setattr(self, current_name, None)
        if self._attr_hvac_mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        self._refresh_supported_features()

    @property
    def hvac_action(self) -> HVACAction | None:
        """Keep a stale action from contradicting the selected operating mode."""
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._attr_hvac_action == HVACAction.OFF:
            # An enabled mode does not establish heating/cooling or idle activity.
            return None
        return self._attr_hvac_action

    @property
    def native_target_temperature(self):
        if self._boiler_dynamic:
            return self._boiler_room_target
        return self._attr_native_target_temperature

    @property
    def state_attributes(self):
        data = dict(super().state_attributes or {})
        data.update(getattr(self, "_attr_extra_state_attributes", None) or {})
        if self._last_non_off_mode not in (None, HVACMode.OFF):
            data["last_non_off_hvac_mode"] = self._last_non_off_mode
        if self._compensation:
            data.update({
                "compensation_status": self._compensation_status,
                "compensation_offset": self._compensation_offset,
                "compensation_setpoint": self._compensation_setpoint,
            })
        if self._boiler_dynamic:
            data.update({
                "boiler_room_target": self._boiler_room_target,
                "boiler_control_status": self._boiler_status,
            })
            if self._config.get("floor_compensation_enabled") and self._floor.timestamp is not None:
                room = self.native_current_temperature
                if room is not None:
                    samples = self._boiler_history.samples
                    if samples:
                        # Round projection to sensor precision to bound recorder churn.
                        data["projected_room_temperature"] = round(getattr(self, "_floor_projection", room), 1)
        return data

    @property
    def extra_restore_state_data(self):
        if self._compensation:
            return RestoredExtraData({
                "setpoint_compensation": self._compensator.as_dict(),
            })
        if not self._boiler_dynamic:
            return super().extra_restore_state_data
        return RestoredExtraData({
            "boiler_heat_accumulation": self._boiler_history.accumulation,
            "boiler_history_timestamp": self._boiler_history.timestamp,
            "floor_control": self._floor.as_dict(),
            "floor_mode_off": self._floor_mode_off,
            "floor_heat_intent": self._floor_heat_intent,
        })

    def _observe_user_command(self, command, args, kwargs) -> None:
        mode = None
        if command == "set_hvac_mode":
            mode = kwargs.get("hvac_mode", args[0] if args else None)
        if command == "turn_off" or mode == HVACMode.OFF:
            # A manual off always wins over automatic floor cycling.
            self._floor_heat_intent = False
            self._floor_mode_off = False
        elif command == "turn_on" or mode == HVACMode.HEAT:
            self._floor_heat_intent = True

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        hvac_mode = _as_hvac_mode(hvac_mode)
        if hvac_mode not in self._attr_hvac_modes:
            raise ValueError(f"Unsupported HVAC mode: {hvac_mode}")
        self._remember_mode(hvac_mode)
        self._attr_hvac_mode = hvac_mode
        if hvac_mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        elif self._attr_hvac_action in {None, HVACAction.OFF}:
            self._attr_hvac_action = HVACAction.IDLE
        self.async_write_ha_state()

    def _default_hvac_mode(self) -> HVACMode:
        if HVACMode.OFF in self._attr_hvac_modes:
            return HVACMode.OFF
        if self._attr_hvac_modes:
            return self._attr_hvac_modes[0]
        return HVACMode.OFF

    def _remember_mode(self, mode):
        if mode != HVACMode.OFF:
            self._last_non_off_mode = mode
        elif self._attr_hvac_mode not in (None, HVACMode.OFF):
            self._last_non_off_mode = self._attr_hvac_mode

    @staticmethod
    def _measured_temperature(temperature):
        if temperature is None or isinstance(temperature, bool):
            return None
        try:
            temperature = float(temperature)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(temperature):
            return None
        return temperature

    def _bounded_temperature(self, temperature):
        temperature = self._measured_temperature(temperature)
        if temperature is None:
            return None
        return max(self._attr_min_temp, min(self._attr_max_temp, temperature))

    def _bounded_humidity(self, humidity, *, measured=False):
        if humidity is None or isinstance(humidity, bool):
            return None
        try:
            humidity = float(humidity)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(humidity):
            return None
        minimum, maximum = (
            (0, 100)
            if measured
            else (self._attr_min_humidity, self._attr_max_humidity)
        )
        return max(minimum, min(maximum, humidity))

    def _validate_temperature(self, temperature) -> float:
        if isinstance(temperature, bool):
            raise ValueError("Temperature must be numeric")
        try:
            temperature = float(temperature)
        except (TypeError, ValueError, OverflowError) as err:
            raise ValueError("Temperature must be numeric") from err
        if not math.isfinite(temperature):
            raise ValueError("Temperature must be finite")
        if not self._attr_min_temp <= temperature <= self._attr_max_temp:
            raise ValueError(
                "Temperature must be within the configured minimum and maximum"
            )
        return nearest_step_value(
            temperature,
            self._attr_min_temp,
            self._attr_max_temp,
            self._attr_target_temperature_step,
        )

    def _command_service_data(self, command, method, args, kwargs) -> dict:
        """Use the same Matter setpoint rounding for source actions."""
        data = super()._command_service_data(command, method, args, kwargs)
        if command == "set_humidity" and "humidity" in data:
            data["humidity"] = self._validate_humidity(data["humidity"])
        # A composite boiler/air-conditioner action can route a room request
        # to the boiler, whose valid water-temperature range is intentionally
        # wider than the currently active air conditioner. Its generated
        # action declares ``optimistic: false`` so source-side clamping owns
        # the final value; applying this virtual entity's AC range here would
        # reject a valid boiler hand-off before that action can run.
        action_spec = self._command_action_spec(command)
        if action_spec is not None and not action_spec[1]:
            return data
        if command == "set_temperature":
            for field_name in (
                ATTR_TEMPERATURE,
                ATTR_TARGET_TEMPERATURE_HIGH,
                ATTR_TARGET_TEMPERATURE_LOW,
            ):
                if field_name in data:
                    data[field_name] = self._validate_temperature(data[field_name])
        return data

    def _validate_humidity(self, humidity) -> float:
        """Validate and align a requested target humidity."""
        if isinstance(humidity, bool):
            raise ValueError("Humidity must be numeric")
        try:
            humidity = float(humidity)
        except (TypeError, ValueError, OverflowError) as err:
            raise ValueError("Humidity must be numeric") from err
        if not math.isfinite(humidity):
            raise ValueError("Humidity must be finite")
        if not self._attr_min_humidity <= humidity <= self._attr_max_humidity:
            raise ValueError(
                "Humidity must be within the configured minimum and maximum"
            )
        return nearest_step_value(
            humidity,
            self._attr_min_humidity,
            self._attr_max_humidity,
            self._attr_target_humidity_step,
        )

    @staticmethod
    def _validate_choice(value: str, values: list[str], label: str) -> str:
        if value not in values:
            raise ValueError(f"Invalid {label}: {value}")
        return value

    def _validate_command_action(self, command, args, kwargs) -> None:
        """Reject invalid mode-selection commands before touching a source."""
        if command == "set_temperature" and ATTR_HVAC_MODE in kwargs:
            mode = _as_hvac_mode(kwargs[ATTR_HVAC_MODE])
            if mode not in self._attr_hvac_modes:
                raise ValueError(f"Unsupported HVAC mode: {mode}")
        if command == "set_humidity":
            self._validate_humidity(args[0] if args else kwargs.get("humidity"))
            return
        if command == "set_hvac_mode":
            hvac_mode = args[0] if args else kwargs.get("hvac_mode")
            hvac_mode = _as_hvac_mode(hvac_mode)
            if hvac_mode not in self._attr_hvac_modes:
                raise ValueError(f"Unsupported HVAC mode: {hvac_mode}")
            return

        command_choices = {
            "set_fan_mode": ("fan_mode", self._attr_fan_modes, "fan mode"),
            "set_preset_mode": (
                "preset_mode", self._attr_preset_modes, "preset mode"
            ),
            "set_swing_mode": (
                "swing_mode", self._attr_swing_modes, "swing mode"
            ),
            "set_swing_horizontal_mode": (
                "swing_horizontal_mode",
                self._attr_swing_horizontal_modes,
                "horizontal swing mode",
            ),
        }
        if choice := command_choices.get(command):
            parameter, values, label = choice
            value = args[0] if args else kwargs.get(parameter)
            self._validate_choice(value, values, label)

    async def async_turn_on(self) -> None:
        # A configured turn_on action decides the real devices' modes; keep the
        # optimistic state aligned with it instead of a remembered mode.
        next_mode = (
            None if self._command_action_spec("turn_on") else self._last_non_off_mode
        )
        if self._attr_hvac_mode != HVACMode.OFF:
            next_mode = self._attr_hvac_mode
        if next_mode not in self._attr_hvac_modes or next_mode == HVACMode.OFF:
            next_mode = next(
                (mode for mode in self._attr_hvac_modes if mode != HVACMode.OFF),
                None,
            )
        if next_mode is None:
            raise NotImplementedError("Climate entity has no non-off HVAC mode")
        self._attr_hvac_mode = next_mode
        self._remember_mode(next_mode)
        if self._attr_hvac_action in {None, HVACAction.OFF}:
            self._attr_hvac_action = HVACAction.IDLE
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        if HVACMode.OFF not in self._attr_hvac_modes:
            raise NotImplementedError("Climate entity does not support the off HVAC mode")
        if self._attr_hvac_mode != HVACMode.OFF:
            self._last_non_off_mode = self._attr_hvac_mode
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_hvac_action = HVACAction.OFF
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        next_temperature = self._attr_native_target_temperature
        next_temperature_high = self._attr_native_target_temperature_high
        next_temperature_low = self._attr_native_target_temperature_low
        next_hvac_mode = self._attr_hvac_mode
        if ATTR_HVAC_MODE in kwargs:
            next_hvac_mode = _as_hvac_mode(kwargs[ATTR_HVAC_MODE])
            if next_hvac_mode not in self._attr_hvac_modes:
                raise ValueError(f"Unsupported HVAC mode: {next_hvac_mode}")
        if ATTR_TEMPERATURE in kwargs:
            next_temperature = self._validate_temperature(kwargs[ATTR_TEMPERATURE])
        if ATTR_TARGET_TEMPERATURE_HIGH in kwargs:
            next_temperature_high = self._validate_temperature(
                kwargs[ATTR_TARGET_TEMPERATURE_HIGH]
            )
        if ATTR_TARGET_TEMPERATURE_LOW in kwargs:
            next_temperature_low = self._validate_temperature(
                kwargs[ATTR_TARGET_TEMPERATURE_LOW]
            )
        if (
            next_temperature_low is not None
            and next_temperature_high is not None
            and next_temperature_low > next_temperature_high
        ):
            raise ValueError(
                "Low target temperature cannot exceed high target temperature"
            )
        self._attr_native_target_temperature = next_temperature
        self._attr_native_target_temperature_high = next_temperature_high
        self._attr_native_target_temperature_low = next_temperature_low
        self._remember_mode(next_hvac_mode)
        self._attr_hvac_mode = next_hvac_mode
        if next_hvac_mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        elif self._attr_hvac_action in {None, HVACAction.OFF}:
            self._attr_hvac_action = HVACAction.IDLE
        self._refresh_supported_features()
        self.async_write_ha_state()

    async def async_set_humidity(self, humidity: int) -> None:
        self._attr_target_humidity = self._validate_humidity(humidity)
        self._refresh_supported_features()
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = self._validate_choice(
            fan_mode, self._attr_fan_modes, "fan mode"
        )
        self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        self._attr_preset_mode = self._validate_choice(
            preset_mode, self._attr_preset_modes, "preset mode"
        )
        self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        self._attr_swing_mode = self._validate_choice(
            swing_mode, self._attr_swing_modes, "swing mode"
        )
        self.async_write_ha_state()

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        self._attr_swing_horizontal_mode = self._validate_choice(
            swing_horizontal_mode,
            self._attr_swing_horizontal_modes,
            "horizontal swing mode",
        )
        self.async_write_ha_state()

    def set_state(self, value) -> None:
        # A disconnected source commonly renders ``unknown`` for legacy value
        # templates.  Never let that transient state make a Climate entity
        # invalid; retain the last valid mode (or off during initial setup).
        if str(value).strip().lower() in {"", "none", "unknown", "unavailable"}:
            if self._attr_hvac_mode not in self._attr_hvac_modes:
                self._attr_hvac_mode = (
                    HVACMode.OFF
                    if HVACMode.OFF in self._attr_hvac_modes
                    else self._attr_hvac_modes[0]
                )
            return
        mode = _as_hvac_mode(value)
        if mode not in self._attr_hvac_modes:
            # State/native templates can be evaluated in the same update while
            # a source changes its advertised modes. Keep the last valid state
            # until the native hvac_modes template catches up. Commands are
            # validated separately before any source service is invoked.
            return
        self._remember_mode(mode)
        self._attr_hvac_mode = mode
        if mode == HVACMode.OFF:
            self._attr_hvac_action = HVACAction.OFF
        elif self._attr_hvac_action in {None, HVACAction.OFF}:
            self._attr_hvac_action = HVACAction.IDLE
