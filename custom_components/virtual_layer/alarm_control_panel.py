import hmac
import time

import voluptuous as vol
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA

from .const import ALARM_CODE_MAX_LENGTH, COMPONENT_DOMAIN, CONF_ALARM_CODE
from .generic import (
    GENERIC_SCHEMA,
    GenericVirtualEntity,
    _safe_bool,
    _supported_feature_mask,
    async_setup_generic_entry,
    async_setup_generic_platform,
)

PLATFORM_DOMAIN = "alarm_control_panel"
DEPENDENCIES = [COMPONENT_DOMAIN]
# Commands that must present the local code. Arming follows code_arm_required;
# trigger never needs a code (it is the panic path).
_DISARM_COMMANDS = frozenset({"alarm_disarm"})
_ARM_COMMANDS = frozenset({
    "alarm_arm_home", "alarm_arm_away", "alarm_arm_night",
    "alarm_arm_vacation", "alarm_arm_custom_bypass",
})
_MAX_CODE_FAILURES = 5
_CODE_LOCKOUT_SECONDS = 30.0

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(GENERIC_SCHEMA)
ENTITY_SCHEMA = vol.Schema(GENERIC_SCHEMA, extra=vol.ALLOW_EXTRA)


class VirtualAlarmControlPanel(GenericVirtualEntity, AlarmControlPanelEntity):
    """Virtual alarm panel using Home Assistant's native service interface."""

    _COMMAND_FEATURES = {
        "alarm_arm_home": AlarmControlPanelEntityFeature.ARM_HOME,
        "alarm_arm_away": AlarmControlPanelEntityFeature.ARM_AWAY,
        "alarm_arm_night": AlarmControlPanelEntityFeature.ARM_NIGHT,
        "alarm_arm_vacation": AlarmControlPanelEntityFeature.ARM_VACATION,
        "alarm_arm_custom_bypass": AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS,
        "alarm_trigger": AlarmControlPanelEntityFeature.TRIGGER,
    }

    def __init__(self, config, old_style: bool):
        super().__init__(config, PLATFORM_DOMAIN, old_style)
        self._attr_changed_by = config.get("changed_by")
        self._attr_code_arm_required = _safe_bool(config.get("code_arm_required", True), True)
        try:
            self._configured_supported_features = _supported_feature_mask(
                config.get("supported_features", 0), AlarmControlPanelEntityFeature
            )
        except ValueError:
            self._configured_supported_features = AlarmControlPanelEntityFeature(0)
        for name in (
            "changed_by", "code_arm_required", "code_format", "supported_features",
            CONF_ALARM_CODE,
        ):
            self._domain_options.pop(name, None)
        local_code = config.get(CONF_ALARM_CODE)
        local_code = (
            str(local_code).strip()
            if isinstance(local_code, (str, int)) and not isinstance(local_code, bool)
            else ""
        )
        self._local_code = (
            local_code if 0 < len(local_code) <= ALARM_CODE_MAX_LENGTH else None
        )
        self._code_failures = 0
        self._code_locked_until = 0.0
        code_format = config.get("code_format")
        try:
            self._attr_code_format = CodeFormat(code_format) if code_format else None
        except ValueError:
            self._attr_code_format = None
        if self._local_code and self._attr_code_format is None:
            self._attr_code_format = (
                CodeFormat.NUMBER if self._local_code.isdigit() else CodeFormat.TEXT
            )
        self._refresh_supported_features()

    def _refresh_supported_features(self) -> None:
        """Expose only the arm and trigger commands configured for this entity."""
        features = self._configured_supported_features
        for command, feature in self._COMMAND_FEATURES.items():
            if command in self._command_actions:
                features |= feature
        self._attr_supported_features = features

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        """Mirror the published state for consumers reading ``alarm_state``."""
        try:
            return AlarmControlPanelState(self._attr_state)
        except ValueError:
            return None

    async def _async_proxy_source_command(self, command: str, command_data: dict) -> None:
        """Never publish an arm/disarm state that no source panel received.

        Home Assistant drops unavailable entities from entity service calls
        without an error, after which the virtual panel would still show
        ``armed_*``/``disarmed`` while the real panel is unchanged.
        """
        sources = [
            entity_id
            for entity_id in dict.fromkeys(self._source_entities)
            if isinstance(entity_id, str)
            and entity_id.startswith(f"{PLATFORM_DOMAIN}.")
            and entity_id != self.entity_id
        ]
        if sources and command.startswith("alarm_"):
            available = [
                entity_id
                for entity_id in sources
                if (state := self.hass.states.get(entity_id)) is None
                or state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            ]
            # Sources that merely lack an arm mode keep the documented local
            # fallback; only a panel whose sources are all offline refuses.
            if not available:
                raise HomeAssistantError(
                    translation_domain=COMPONENT_DOMAIN,
                    translation_key="alarm_source_unavailable",
                )
        await super()._async_proxy_source_command(command, command_data)

    async def _async_set_alarm_state(self, state: str) -> None:
        """Publish the local state after configurable command actions complete."""
        self._attr_state = state
        self.async_write_ha_state()

    def _source_supports_proxy_command(self, command: str, entity_id: str) -> bool:
        """Do not send unsupported arm modes to a source alarm integration.

        Alarmo versions which do not advertise ``ARM_CUSTOM_BYPASS`` reject
        the service call at Home Assistant's entity-service layer.  A virtual
        panel can still use a configured action for that command (or retain
        its local optimistic state), but its source must not receive a call it
        declares unsupported.
        """
        feature = self._COMMAND_FEATURES.get(command)
        if feature is None:
            return True
        state = self.hass.states.get(entity_id)
        if state is None:
            # Preserve legacy proxy behaviour until a source publishes state.
            return True
        raw_features = state.attributes.get("supported_features", 0)
        if isinstance(raw_features, bool):
            return False
        try:
            return bool(int(raw_features) & int(feature))
        except (TypeError, ValueError, OverflowError):
            return False

    def _check_local_code(self, command: str, code) -> None:
        """Validate the optional local code in constant time, with lockout."""
        if not self._local_code:
            return
        if command not in _DISARM_COMMANDS and not (
            command in _ARM_COMMANDS and self._attr_code_arm_required
        ):
            return
        now = time.monotonic()
        if now < self._code_locked_until:
            raise ServiceValidationError(
                translation_domain=COMPONENT_DOMAIN,
                translation_key="alarm_code_locked",
            )
        supplied = str(code).strip() if isinstance(code, (str, int)) and not isinstance(code, bool) else ""
        if hmac.compare_digest(supplied.encode(), self._local_code.encode()):
            self._code_failures = 0
            return
        self._code_failures += 1
        if self._code_failures >= _MAX_CODE_FAILURES:
            self._code_failures = 0
            self._code_locked_until = now + _CODE_LOCKOUT_SECONDS
        raise ServiceValidationError(
            translation_domain=COMPONENT_DOMAIN,
            translation_key="invalid_alarm_code",
        )

    def _validate_command_action(self, command, args, kwargs) -> None:
        """Reject a wrong code before any source action or proxy call runs."""
        super()._validate_command_action(command, args, kwargs)
        if command.startswith("alarm_"):
            self._check_local_code(command, args[0] if args else kwargs.get("code"))
            # The wrapped native method must not count the same attempt again.
            self._code_checked_command = command

    def _code_already_checked(self, command: str) -> bool:
        checked = getattr(self, "_code_checked_command", None) == command
        self._code_checked_command = None
        return checked

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Disarm the virtual panel after running its configured action."""
        if not self._code_already_checked("alarm_disarm"):
            self._check_local_code("alarm_disarm", code)
        await self._async_set_alarm_state("disarmed")

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Arm the virtual panel in home mode."""
        if not self._code_already_checked("alarm_arm_home"):
            self._check_local_code("alarm_arm_home", code)
        await self._async_set_alarm_state("armed_home")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Arm the virtual panel in away mode."""
        if not self._code_already_checked("alarm_arm_away"):
            self._check_local_code("alarm_arm_away", code)
        await self._async_set_alarm_state("armed_away")

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Arm the virtual panel in night mode."""
        if not self._code_already_checked("alarm_arm_night"):
            self._check_local_code("alarm_arm_night", code)
        await self._async_set_alarm_state("armed_night")

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        """Arm the virtual panel in vacation mode."""
        if not self._code_already_checked("alarm_arm_vacation"):
            self._check_local_code("alarm_arm_vacation", code)
        await self._async_set_alarm_state("armed_vacation")

    async def async_alarm_arm_custom_bypass(self, code: str | None = None) -> None:
        """Arm the virtual panel in custom bypass mode."""
        if not self._code_already_checked("alarm_arm_custom_bypass"):
            self._check_local_code("alarm_arm_custom_bypass", code)
        await self._async_set_alarm_state("armed_custom_bypass")

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Trigger the virtual alarm."""
        await self._async_set_alarm_state("triggered")

    def _apply_native_template_value(self, name: str, value) -> bool:
        if name == "supported_features":
            value = _supported_feature_mask(value, AlarmControlPanelEntityFeature)
            changed = self._configured_supported_features != value
            self._configured_supported_features = value
            return changed
        if name == "code_format":
            value = CodeFormat(value) if value is not None and value != "" else None
        return super()._apply_native_template_value(name, value)

    def _native_templates_applied(self) -> None:
        """Recompute advertised features after native templates update them."""
        self._refresh_supported_features()


async def async_setup_platform(hass, config, async_add_entities, _discovery_info=None):
    await async_setup_generic_platform(hass, config, async_add_entities, PLATFORM_DOMAIN)


async def async_setup_entry(hass, entry, async_add_entities):
    await async_setup_generic_entry(
        hass,
        entry,
        async_add_entities,
        PLATFORM_DOMAIN,
        ENTITY_SCHEMA,
        VirtualAlarmControlPanel,
    )
