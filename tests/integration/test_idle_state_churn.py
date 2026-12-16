"""Idle virtual entities must not keep writing Recorder state rows."""

from collections import Counter
from datetime import timedelta

from homeassistant.const import EVENT_STATE_CHANGED
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.virtual_layer.const import (
    ATTR_DEVICES,
    ATTR_GROUP_NAME,
    COMPONENT_DOMAIN,
    VIRTUAL_ENTITY_DOMAINS,
)
from tests.integration.test_entity_domain_coverage import _raw_ui_entity


async def test_idle_entities_do_not_churn_recorded_states(
    hass, tmp_path, monkeypatch, freezer
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    entry = MockConfigEntry(
        domain=COMPONENT_DOMAIN,
        title="idle",
        data={ATTR_GROUP_NAME: "idle"},
        options={ATTR_DEVICES: {"Idle Device": [
            _raw_ui_entity(domain) for domain in VIRTUAL_ENTITY_DOMAINS
        ]}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Let start-up settle (grace windows, first pulls) before counting.
    for _ in range(12):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    changes = Counter()
    changed_keys = {}

    def record(event):
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None:
            return
        changes[new.entity_id] += 1
        keys = {
            key for key in set(old.attributes) | set(new.attributes)
            if old.attributes.get(key) != new.attributes.get(key)
        }
        if old.state != new.state:
            keys.add("<state>")
        changed_keys.setdefault(new.entity_id, set()).update(keys)

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    for _ in range(120):
        freezer.tick(timedelta(seconds=15))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    noisy = {
        entity_id: (count, sorted(changed_keys.get(entity_id, ())))
        for entity_id, count in changes.items()
        # Home Assistant core rotates camera/image access tokens every 5 min.
        if count > 2 and changed_keys.get(entity_id) != {"access_token"}
    }
    assert not noisy, noisy


async def test_keyless_legacy_entities_keep_unique_ids_after_deletion(
    hass, tmp_path, monkeypatch
):
    """Index-derived legacy identities are persisted before they can shift."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.virtual_layer.const import ATTR_ENTITY_KEY

    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    first = {"platform": "switch", "name": "First", "entity_id": "switch.first"}
    second = {"platform": "switch", "name": "Second", "entity_id": "switch.second"}
    entry = MockConfigEntry(
        domain=COMPONENT_DOMAIN,
        title="legacy",
        data={ATTR_GROUP_NAME: "legacy"},
        options={ATTR_DEVICES: {"Legacy": [first, second]}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    stored = entry.options[ATTR_DEVICES]["Legacy"]
    assert all(isinstance(item.get(ATTR_ENTITY_KEY), str) for item in stored)
    registry = er.async_get(hass)
    unique_id = registry.async_get("switch.second").unique_id

    hass.config_entries.async_update_entry(
        entry, options={ATTR_DEVICES: {"Legacy": [dict(stored[1])]}},
    )
    await hass.async_block_till_done()

    assert registry.async_get("switch.second").unique_id == unique_id
    assert hass.states.get("switch.second") is not None


async def test_tracker_timer_does_not_force_identical_recorder_rows(
    hass, tmp_path, monkeypatch, freezer
):
    """Re-evaluation timers must not record unchanged tracker states."""
    from custom_components.virtual_layer.const import ATTR_ENTITY_KEY

    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(tmp_path / "meta.json"),
    )
    hass.states.async_set(
        "device_tracker.phone", "not_home",
        {"latitude": 37.5, "longitude": 127.0, "gps_accuracy": 10},
    )
    entry = MockConfigEntry(
        domain=COMPONENT_DOMAIN,
        title="tracker",
        data={ATTR_GROUP_NAME: "tracker"},
        options={ATTR_DEVICES: {"Tracker": [{
            ATTR_ENTITY_KEY: "tracker-key",
            "platform": "device_tracker",
            "name": "Person",
            "entity_id": "device_tracker.person",
            "source_entities": ["device_tracker.phone"],
            "location_helper": {"distance_threshold_meters": 300},
        }]}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    writes = []
    hass.bus.async_listen(
        EVENT_STATE_CHANGED,
        lambda event: writes.append(event)
        if event.data["entity_id"] == "device_tracker.person" else None,
    )
    for _ in range(20):
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert len(writes) <= 1


def test_image_ignores_access_token_rotation_only():
    from types import SimpleNamespace

    from homeassistant.core import State

    from custom_components.virtual_layer.image import _only_token_rotated

    old = State("camera.door", "idle", {"access_token": "a", "entity_picture": "/x?token=a"})
    rotated = State("camera.door", "idle", {"access_token": "b", "entity_picture": "/x?token=b"})
    moved = State("camera.door", "recording", {"access_token": "b"})
    event = lambda new: SimpleNamespace(data={"old_state": old, "new_state": new})
    assert _only_token_rotated(event(rotated))
    assert not _only_token_rotated(event(moved))
    assert not _only_token_rotated(None)
    other_picture = State("camera.door", "idle", {"access_token": "b", "entity_picture": "/y?token=b"})
    assert not _only_token_rotated(event(other_picture))
