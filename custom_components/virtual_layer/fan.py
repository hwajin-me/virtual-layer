"""
This component provides support for a virtual fan.

Borrowed heavily from components/demo/fan.py
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.fan import (
    ATTR_DIRECTION,
    ATTR_OSCILLATING,
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    FanEntity,
    FanEntityFeature,
)
from homeassistant.components.fan import (
    DOMAIN as PLATFORM_DOMAIN,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import get_entity_configs
from .const import *
from .entity import VirtualEntity, nonnegative_int, virtual_schema
from .fan_options import (
    manual_preset_mode,
    migrate_legacy_fan_attributes,
    normalize_preset_modes,
    resolve_preset_mode,
)

_LOGGER = logging.getLogger(__name__)

DEPENDENCIES = [COMPONENT_DOMAIN]

CONF_DIRECTION = "direction"
CONF_MODES = "modes"
CONF_OSCILLATE = "oscillate"
CONF_PERCENTAGE = "percentage"
CONF_PRESET_MODE = "preset_mode"
CONF_CURRENT_DIRECTION = "current_direction"
CONF_OSCILLATING = "oscillating"
CONF_SPEED = "speed"
CONF_SPEED_COUNT = "speed_count"

DEFAULT_FAN_VALUE = "off"

BASE_SCHEMA = virtual_schema(
    DEFAULT_FAN_VALUE,
    {
        vol.Optional(CONF_SPEED, default=False): cv.boolean,
        vol.Optional(CONF_SPEED_COUNT, default=0): nonnegative_int,
        vol.Optional(CONF_OSCILLATE, default=False): cv.boolean,
        vol.Optional(CONF_DIRECTION, default=False): cv.boolean,
        vol.Optional(CONF_MODES, default=list): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_PERCENTAGE): vol.All(
            nonnegative_int, vol.Range(max=100)
        ),
        vol.Optional(CONF_PRESET_MODE): cv.string,
        vol.Optional(CONF_CURRENT_DIRECTION): vol.In({"forward", "reverse"}),
        vol.Optional(CONF_OSCILLATING): cv.boolean,
    },
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(BASE_SCHEMA)

FAN_SCHEMA = vol.Schema(BASE_SCHEMA)


def normalize_domain_options(config):
    """Promote legacy attributes before persisted-data validation."""
    return migrate_legacy_fan_attributes(config)


def validate_domain_options(config) -> None:
    """Validate fan feature and initial-state relationships."""
    if str(config.get(CONF_INITIAL_VALUE, "off")).lower() not in {"on", "off"}:
        raise vol.Invalid("initial_value must be on or off")
    modes = config.get(CONF_MODES, [])
    if any(not str(mode).strip() for mode in modes):
        raise vol.Invalid("modes cannot contain empty values")
    if len(set(modes)) != len(modes):
        raise vol.Invalid("modes cannot contain duplicate values")
    preset_mode = config.get(CONF_PRESET_MODE)
    if preset_mode is not None and preset_mode not in modes:
        raise vol.Invalid("preset_mode must be included in modes")
    if config.get(CONF_CURRENT_DIRECTION) is not None and not config.get(CONF_DIRECTION):
        raise vol.Invalid("current_direction requires direction support")
    if config.get(CONF_OSCILLATING) and not config.get(CONF_OSCILLATE):
        raise vol.Invalid("oscillating requires oscillation support")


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
    for entity in get_entity_configs(hass, entry.data[ATTR_GROUP_NAME], PLATFORM_DOMAIN):
        entity = FAN_SCHEMA(migrate_legacy_fan_attributes(entity))
        entities.append(VirtualFan(entity, False))
    async_add_entities(entities)


class VirtualFan(VirtualEntity, FanEntity):
    """A demonstration fan component."""

    _attr_translation_key = "virtual"

    def __init__(self, config, old_style: bool):
        """Initialize the entity."""
        super().__init__(config, PLATFORM_DOMAIN, old_style)

        # Modes if supported
        self._attr_preset_modes = config.get(CONF_MODES)

        # Try for speed count then speed.
        #  - speed_count; number of speeds we support
        #  - speed == True; 3 speeds
        #  - speed == False; no speeds
        self._attr_speed_count = config.get(CONF_SPEED_COUNT)
        if config.get(CONF_SPEED, False):
            self._attr_speed_count = 3

        self._enable_turn_on_off_backwards_compatibility = False
        self._attr_current_direction = None
        self._attr_oscillating = None
        self._attr_percentage = None
        self._attr_preset_mode = None
        self._reported_is_on: bool | None = None
        self._configured_percentage = self._safe_percentage(
            config.get(CONF_PERCENTAGE)
        )
        if self._configured_percentage is not None:
            self._configured_percentage = self._nearest_percentage(
                self._configured_percentage
            )
        self._configured_preset_mode = config.get(CONF_PRESET_MODE)
        self._attr_supported_features = FanEntityFeature(0)
        self._refresh_supported_features()

        _LOGGER.debug(f"VirtualFan: {self.name} created")

    def _valid_preset_mode_or_raise(self, preset_mode: str) -> None:
        """Allow a stale known wind name only when its counterpart is valid."""
        if resolve_preset_mode(self.preset_modes, preset_mode) is None:
            super()._valid_preset_mode_or_raise(preset_mode)

    def _refresh_supported_features(self) -> None:
        """Recalculate features after a capability template changes."""
        features = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if (
            self._attr_speed_count > 0
            or "set_percentage" in self._command_actions
        ):
            features |= FanEntityFeature.SET_SPEED
        if (
            self._config.get(CONF_OSCILLATE, False)
            or self._attr_oscillating is not None
            or "oscillate" in self._command_actions
        ):
            features |= FanEntityFeature.OSCILLATE
        if (
            self._config.get(CONF_DIRECTION, False)
            or self._attr_current_direction in {"forward", "reverse"}
            or "set_direction" in self._command_actions
        ):
            features |= FanEntityFeature.DIRECTION
        if self._attr_preset_modes or "set_preset_mode" in self._command_actions:
            features |= FanEntityFeature.PRESET_MODE
        self._attr_supported_features = features

    @property
    def is_on(self) -> bool:
        """Keep explicit source power independent of missing speed telemetry."""
        if self._reported_is_on is not None:
            return self._reported_is_on
        return bool(self._attr_percentage) or self._attr_preset_mode is not None

    @property
    def speed_count(self) -> int:
        """Return a non-zero step count whenever percentage control is exposed."""
        if self._attr_speed_count > 0:
            return self._attr_speed_count
        # A customized set_percentage action can expose SET_SPEED even when
        # the source does not publish percentage_step. Treat that as continuous
        # percentage control instead of letting HA calculate 100 / 0.
        return 100

    def _create_state(self, config):
        super()._create_state(config)

        if self._attr_supported_features & FanEntityFeature.DIRECTION:
            self._attr_current_direction = config.get(
                CONF_CURRENT_DIRECTION, "forward"
            )
        if self._attr_supported_features & FanEntityFeature.OSCILLATE:
            self._attr_oscillating = config.get(CONF_OSCILLATING, False)
        self._apply_initial_power_state(config.get(CONF_INITIAL_VALUE))

    def _sources_pending_startup(self) -> bool:
        """Let paired speed helpers fall back to a live fan during recovery."""
        sources = self._source_entities
        fans = [source for source in sources if source.startswith("fan.")]
        numbers = [source for source in sources if source.split(".", 1)[0] in {"number", "input_number"}]
        if len(sources) == 2 and len(fans) == len(numbers) == 1:
            state = self.hass.states.get(fans[0])
            pending = state is None or state.state in {"unknown", "unavailable"}
        else:
            pending = super()._sources_pending_startup()
        # Once a live snapshot has been applied, a later outage is not startup.
        # Keeping the grace flag armed would freeze the last speed on outages.
        if not pending:
            self._startup_source_grace = False
        return pending

    def _restore_state(self, state, config):
        super()._restore_state(state, config)

        if self._attr_supported_features & FanEntityFeature.DIRECTION:
            direction = state.attributes.get(ATTR_DIRECTION)
            self._attr_current_direction = (
                direction
                if direction in {"forward", "reverse"}
                else config.get(CONF_CURRENT_DIRECTION, "forward")
            )
        if self._attr_supported_features & FanEntityFeature.OSCILLATE:
            oscillating = state.attributes.get(ATTR_OSCILLATING)
            self._attr_oscillating = (
                oscillating
                if isinstance(oscillating, bool)
                else config.get(CONF_OSCILLATING, False)
            )
        restored_percentage = self._safe_percentage(
            state.attributes.get(ATTR_PERCENTAGE)
        )
        preset_mode = state.attributes.get(ATTR_PRESET_MODE)
        restored_preset_mode = (
            preset_mode if preset_mode in self._attr_preset_modes else None
        )
        restored_state = self._restored_state_value(state, config)
        if str(restored_state).lower() == "on":
            self._attr_preset_mode = restored_preset_mode
            self._attr_percentage = restored_percentage
            if self._attr_preset_mode is None and not self._attr_percentage:
                self._apply_initial_power_state("on")
        else:
            self._attr_percentage = 0
            self._attr_preset_mode = None

    def _apply_initial_power_state(self, value) -> None:
        """Apply a configured or fallback power state without writing to HA."""
        if str(value).lower() not in {"y", "yes", "t", "true", "on", "1"}:
            self._attr_percentage = 0
            self._attr_preset_mode = None
            return
        if self._configured_preset_mode in self._attr_preset_modes:
            self._attr_preset_mode = self._configured_preset_mode
            self._attr_percentage = self._configured_percentage
            return
        self._attr_preset_mode = None
        self._attr_percentage = self._configured_percentage or 67

    @staticmethod
    def _safe_percentage(value) -> int | None:
        """Return a valid restored percentage or unknown."""
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(parsed) or not 0 <= parsed <= 100:
            return None
        return round(parsed)

    async def _async_adjust_speed(
        self, modifier: int, percentage_step: int | None
    ) -> None:
        """Move one discrete speed without re-snapping HA's truncated percent."""
        speed_count = self.speed_count
        if percentage_step is not None or not speed_count or speed_count <= 0:
            await super()._async_adjust_speed(modifier, percentage_step)
            return
        speed_index = round((self.percentage or 0) * speed_count / 100)
        speed_index = max(0, min(speed_count, speed_index + modifier))
        await self.async_set_percentage(round(speed_index * 100 / speed_count))

    def _nearest_percentage(self, percentage: int) -> int:
        """Snap a percentage to the speed interval advertised to HA."""
        if percentage == 0 or self._attr_speed_count <= 0:
            return percentage
        if self._attr_speed_count == 3:
            # Home Assistant's three visible fan levels are 33, 67 and 100.
            # Treat them as intervals, not nearest mathematical points: a
            # request just above 33 must select medium, and one just above 67
            # must select high.
            if percentage <= 33:
                return 33
            if percentage <= 67:
                return 67
            return 100
        speed_index = math.floor(
            ((percentage * self._attr_speed_count) / 100) + 0.5
        )
        speed_index = max(1, min(self._attr_speed_count, speed_index))
        return round((speed_index * 100) / self._attr_speed_count)

    def _command_service_data(self, command, method, args, kwargs) -> dict:
        """Expose fixed percentages to generated and customized command actions."""
        data = super()._command_service_data(command, method, args, kwargs)
        if data.get("preset_mode") is not None:
            data["preset_mode"] = resolve_preset_mode(self.preset_modes, data["preset_mode"])
        if command == "turn_on" and data.get("preset_mode"):
            data.pop("percentage", None)
        if command in {"set_percentage", "turn_on"} and "percentage" in data:
            percentage = self._safe_percentage(data["percentage"])
            if percentage is not None:
                data["percentage"] = self._nearest_percentage(percentage)
        return data

    def _validate_command_action(self, command, args, kwargs) -> None:
        """Reject invalid arguments before changing a preset or source value."""
        if command == "set_direction":
            value = args[0] if args else kwargs.get("direction")
            if value not in {"forward", "reverse"}:
                raise ValueError(f"Invalid fan direction: {value}")
        elif command == "oscillate":
            value = args[0] if args else kwargs.get("oscillating")
            if not isinstance(value, bool):
                raise TypeError("Oscillating must be a boolean")
        if command in {"set_percentage", "turn_on"}:
            value = kwargs.get("percentage", args[0] if args else None)
            if (value is not None or command == "set_percentage") and self._safe_percentage(value) is None:
                raise ValueError("Fan percentage must be between 0 and 100")
        if command == "set_preset_mode":
            preset = kwargs.get("preset_mode", args[0] if args else None)
        elif command == "turn_on":
            preset = kwargs.get("preset_mode", args[1] if len(args) > 1 else None)
        else:
            return
        if (preset is not None or command == "set_preset_mode") and resolve_preset_mode(self.preset_modes, preset) is None:
            raise ValueError(f"Invalid preset mode: {preset}")

    def _preserve_optimistic_command_state(self, command, args, kwargs) -> bool:
        """Keep fan-off responsive until the physical source reports back."""
        if command == "turn_off":
            return True
        if command != "set_percentage":
            return False
        requested = kwargs.get("percentage", args[0] if args else None)
        return self._safe_percentage(requested) == 0

    def _update_attributes(self):
        super()._update_attributes()
        feature_attributes = (
            (
                ATTR_DIRECTION,
                self._attr_current_direction,
                FanEntityFeature.DIRECTION,
            ),
            (
                ATTR_OSCILLATING,
                self._attr_oscillating,
                FanEntityFeature.OSCILLATE,
            ),
            (ATTR_PERCENTAGE, self._attr_percentage, FanEntityFeature.SET_SPEED),
            (ATTR_PRESET_MODE, self._attr_preset_mode, FanEntityFeature.PRESET_MODE),
        )
        self._attr_extra_state_attributes.update(
            {
                name: value
                for name, value, feature in feature_attributes
                if value is not None and feature in self._attr_supported_features
            }
        )

    def _apply_native_template_value(self, name: str, value) -> bool:
        if name == "modes":
            name = "preset_modes"
        if name == "preset_modes":
            if not isinstance(value, (list, tuple)):
                raise ValueError("preset_modes must render a list")
            value = normalize_preset_modes(value)
        elif name == "preset_mode":
            value = None if value is None else str(value).strip() or None
        elif name == "percentage":
            if value is not None:
                parsed_percentage = self._safe_percentage(value)
                if parsed_percentage is None:
                    raise ValueError("percentage must be between 0 and 100")
                value = parsed_percentage
        elif name == "speed_count":
            if value is None:
                value = 0
            if isinstance(value, bool):
                raise ValueError("speed_count must be an integer")
            value = int(value)
            if value < 0:
                raise ValueError("speed_count cannot be negative")
        elif name == "current_direction":
            value = None if value is None else str(value).strip().lower() or None
            if value is not None and value not in {"forward", "reverse"}:
                raise ValueError("current_direction must be forward or reverse")
        elif (
            name == "oscillating"
            and value is not None
            and not isinstance(value, bool)
        ):
            value = self._template_to_bool(value)
        elif name in {"state", "is_on"}:
            old_is_on = self.is_on
            requested_is_on = self._template_to_bool(value)
            self._reported_is_on = requested_is_on
            if not requested_is_on:
                self._apply_initial_power_state("off")
            return old_is_on != self.is_on
        return super()._apply_native_template_value(name, value)

    def _native_templates_applied(self) -> None:
        if self._reported_is_on is False:
            self._attr_percentage = 0
            self._attr_preset_mode = None
        if self._attr_preset_mode not in self._attr_preset_modes:
            self._attr_preset_mode = resolve_preset_mode(self._attr_preset_modes, self._attr_preset_mode)
        self._refresh_supported_features()

    def _set_percentage(self, percentage: int) -> None:
        if isinstance(percentage, bool):
            raise ValueError("Fan percentage must be between 0 and 100")
        percentage = self._safe_percentage(percentage)
        if percentage is None:
            raise ValueError("Fan percentage must be between 0 and 100")
        self._attr_percentage = self._nearest_percentage(percentage)
        if self._reported_is_on is not None:
            self._reported_is_on = percentage > 0
        self._attr_preset_mode = (
            manual_preset_mode(self.preset_modes, self._attr_preset_mode)
            if percentage > 0 else None
        )
        self._update_attributes()
        self._schedule_state_update()

    def _set_preset_mode(self, preset_mode: str) -> None:
        preset_mode = resolve_preset_mode(self.preset_modes, preset_mode)
        if preset_mode in self.preset_modes:
            if self._reported_is_on is not None:
                self._reported_is_on = True
            self._attr_preset_mode = preset_mode
            self._update_attributes()
            self._schedule_state_update()
        else:
            raise ValueError(f"Invalid preset mode: {preset_mode}")

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the speed of the fan, as a percentage."""
        _LOGGER.debug(f"setting {self.name} pcent to {percentage}")
        self._set_percentage(percentage)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode."""
        _LOGGER.debug(f"setting {self.name} mode to {preset_mode}")
        self._set_preset_mode(preset_mode)

    async def async_turn_on(
            self,
            percentage: int | None = None,
            preset_mode: str | None = None,
            **kwargs: Any,
    ) -> None:
        """Turn on the entity."""
        _LOGGER.debug(f"turning {self.name} on")
        if preset_mode:
            self._set_preset_mode(preset_mode)
            return

        if percentage is None:
            if self._attr_preset_mode in self._attr_preset_modes:
                self._set_preset_mode(self._attr_preset_mode)
                return
            percentage = self._attr_percentage or self._configured_percentage or 67
        self._set_percentage(percentage)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the entity."""
        _LOGGER.debug(f"turning {self.name} off")
        self._set_percentage(0)

    async def async_set_direction(self, direction: str) -> None:
        """Set the direction of the fan."""
        _LOGGER.debug(f"setting direction of {self.name} to {direction}")
        if direction not in {"forward", "reverse"}:
            raise ValueError(f"Invalid fan direction: {direction}")
        self._attr_current_direction = direction
        self._update_attributes()
        self._schedule_state_update()

    async def async_oscillate(self, oscillating: bool) -> None:
        """Set oscillation."""
        _LOGGER.debug(f"setting oscillate of {self.name} to {oscillating}")
        if not isinstance(oscillating, bool):
            raise TypeError("Oscillating must be a boolean")
        self._attr_oscillating = oscillating
        self._update_attributes()
        self._schedule_state_update()

    def set_state(self, value) -> None:
        value = str(value).lower()
        if value in ["y", "yes", "t", "true", "on", "1"]:
            # Legacy value templates report power separately from speed/preset
            # telemetry, just like the dedicated native is_on template.
            self._reported_is_on = True
            self._set_percentage(67)
        elif value in ["n", "no", "f", "false", "off", "0"]:
            self._reported_is_on = False
            self._set_percentage(0)
        else:
            self._set_percentage(int(value))
