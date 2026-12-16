"""Runtime-only reverse references on the devices providing source entities."""

from collections.abc import Mapping
from math import isfinite

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_ICON,
    CONF_NAME,
    MATCH_ALL,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .cfg import _diagnostic_source_entities
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_UNIQUE_ID,
    COMPONENT_DOMAIN,
    DIAGNOSTIC_UNIQUE_ID_MARKER,
)

SOURCE_USAGE = "_source_usage"


@callback
def async_append_source_usage_sensors(hass, entry, entities):
    """Build one live reverse reference per source/target without saving options."""
    usages = {}
    for records in entities.values():
        for entity in records:
            if not isinstance(entity, Mapping):
                continue
            if DIAGNOSTIC_UNIQUE_ID_MARKER in entity.get(ATTR_UNIQUE_ID, ""):
                continue
            virtual_entity_id = entity.get(ATTR_ENTITY_ID)
            if not isinstance(virtual_entity_id, str):
                continue
            for source in _diagnostic_source_entities(entity):
                if source != virtual_entity_id:
                    usages.setdefault(source, {})[virtual_entity_id] = entity

    registry = er.async_get(hass)
    for source, targets in sorted(usages.items()):
        source_entry = registry.async_get(source)
        legacy_unique_id = (
            f"{entry.entry_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}source_usage:{source}"
        )
        for index, (target_id, target) in enumerate(sorted(targets.items())):
            unique_id = f"{legacy_unique_id}:{target[ATTR_UNIQUE_ID]}"
            # Reuse the old count sensor for the first target, preserving its
            # entity ID and user registry customizations. Subsequent targets
            # receive separate sensors so no current state is ambiguous.
            legacy_id = registry.async_get_entity_id(
                "sensor", COMPONENT_DOMAIN, legacy_unique_id,
            )
            if index == 0 and legacy_id is not None and registry.async_get_entity_id(
                "sensor", COMPONENT_DOMAIN, unique_id,
            ) is None:
                registry.async_update_entity(legacy_id, new_unique_id=unique_id)
            target_entry = registry.async_get(target_id)
            target_name = (
                (target_entry.name if target_entry else None)
                or target.get(CONF_NAME)
                or target_id
            )
            registered = registry.async_get_or_create(
                "sensor",
                COMPONENT_DOMAIN,
                unique_id,
                config_entry=entry,
                device_id=source_entry.device_id if source_entry else None,
                suggested_object_id=(
                    f"{source.replace('.', '_')}_{target_id.replace('.', '_')}_virtual"
                ),
            )
            entities.setdefault("sensor", []).append({
                ATTR_ENTITY_ID: registered.entity_id,
                ATTR_UNIQUE_ID: unique_id,
                CONF_NAME: f"{target_name} ({target_id})",
                CONF_ICON: "mdi:link-variant",
                SOURCE_USAGE: {
                    "source_entity_id": source,
                    "virtual_entity_id": target_id,
                    "virtual_entities": [target_id],
                    ATTR_CONFIG_ENTRY_ID: entry.entry_id,
                },
            })


# Every state write is one Recorder row, and Home Assistant lets neither an
# integration nor an entity opt out of those rows. The target already has its
# own full history, so a mirror follows discrete changes (on/off, availability)
# at once but samples continuously changing numbers once per window.
MIRROR_WINDOW_SECONDS = 300
MIRROR_DISCRETE_WRITES_PER_WINDOW = 10


def _is_number(value) -> bool:
    try:
        return isfinite(float(value))
    except (TypeError, ValueError):
        return False


class SourceUsageSensor(SensorEntity):
    """Mirror a virtual target's state on its source's existing device."""

    _unrecorded_attributes = frozenset({MATCH_ALL})

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:link-variant"

    def __init__(self, config):
        self.entity_id = config[ATTR_ENTITY_ID]
        self._attr_unique_id = config[ATTR_UNIQUE_ID]
        self._attr_name = config[CONF_NAME]
        self._attr_extra_state_attributes = config[SOURCE_USAGE]
        self._source_entity_id = config[SOURCE_USAGE]["source_entity_id"]
        self._target_entity_id = config[SOURCE_USAGE]["virtual_entity_id"]
        self._window_started = None
        self._window_writes = 0
        self._cancel_trailing = None

    @callback
    def _async_refresh_target(self):
        target = self.hass.states.get(self._target_entity_id)
        self._attr_available = target is not None and target.state != STATE_UNAVAILABLE
        self._attr_native_value = (
            target.state
            if target is not None and target.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            else None
        )
        registry = er.async_get(self.hass)
        target_entry = registry.async_get(self._target_entity_id)
        target_name = (target_entry.name if target_entry else None) or (
            target.name if target else None
        )
        if target_name:
            self._attr_name = f"{target_name} ({self._target_entity_id})"
            own_entry = registry.async_get(self.entity_id)
            if own_entry is not None and own_entry.original_name != self._attr_name:
                registry.async_update_entity(
                    self.entity_id, original_name=self._attr_name,
                )

    @callback
    def _async_publish(self):
        """Write the target's current state now."""
        self._async_cancel_trailing()
        self._async_refresh_target()
        self.async_write_ha_state()

    @callback
    def _async_cancel_trailing(self):
        if self._cancel_trailing is not None:
            self._cancel_trailing()
            self._cancel_trailing = None

    @callback
    def _async_target_state_changed(self, event):
        """Mirror a target change within the per-window write budget."""
        target = event.data.get("new_state")
        value = (
            target.state
            if target is not None and target.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            else None
        )
        available = target is not None and target.state != STATE_UNAVAILABLE
        if value == self._attr_native_value and available == self._attr_available:
            # Attribute-only update, or the value returned before a pending write.
            self._async_cancel_trailing()
            return
        now = self.hass.loop.time()
        if self._window_started is None or now - self._window_started >= MIRROR_WINDOW_SECONDS:
            self._window_started, self._window_writes = now, 0
        budget = (
            1 if _is_number(value) and _is_number(self._attr_native_value)
            else MIRROR_DISCRETE_WRITES_PER_WINDOW
        )
        if self._window_writes < budget:
            self._window_writes += 1
            self._async_publish()
        elif self._cancel_trailing is None:
            self._cancel_trailing = async_call_later(
                self.hass,
                self._window_started + MIRROR_WINDOW_SECONDS - now,
                self._async_trailing_write,
            )

    @callback
    def _async_trailing_write(self, _now):
        """Publish the latest value a spent budget held back."""
        self._cancel_trailing = None
        self._window_started, self._window_writes = self.hass.loop.time(), 1
        self._async_publish()

    @callback
    def _async_sync_source_device(self):
        """Attach to an existing device without adopting or modifying it."""
        registry = er.async_get(self.hass)
        source = registry.async_get(self._source_entity_id)
        own_entry = registry.async_get(self.entity_id)
        device_id = source.device_id if source else None
        if own_entry is not None and own_entry.device_id != device_id:
            registry.async_update_entity(self.entity_id, device_id=device_id)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._async_sync_source_device()
        self._async_refresh_target()

        self.async_on_remove(self._async_cancel_trailing)
        self.async_on_remove(async_track_state_change_event(
            self.hass, [self._target_entity_id], self._async_target_state_changed,
        ))

        @callback
        def source_registry_changed(event):
            old_entity_id = event.data.get("old_entity_id")
            if old_entity_id and old_entity_id == self._source_entity_id:
                # Follow a renamed source instead of detaching from its device.
                self._source_entity_id = event.data.get(ATTR_ENTITY_ID)
            if self._source_entity_id in (
                event.data.get(ATTR_ENTITY_ID), event.data.get("old_entity_id"),
            ):
                self._async_sync_source_device()
            if event.data.get(ATTR_ENTITY_ID) == self._target_entity_id:
                self._async_publish()

        self.async_on_remove(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, source_registry_changed,
        ))
