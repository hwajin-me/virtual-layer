"""Unit tests for Virtual Layer config and metadata helpers."""

import json

import pytest
from homeassistant.const import ATTR_ENTITY_ID, ATTR_RESTORED, CONF_PLATFORM, CONF_UNIT_OF_MEASUREMENT

from custom_components.virtual_layer import cfg as cfg_module
from custom_components.virtual_layer.cfg import (
    BlendedCfg,
    _async_load_json,
    _async_save_json,
    _delete_meta_data,
    _device_config_for_key,
    _make_entity_id,
    _normalize_common_entity_config,
    _rename_meta_data,
)
from custom_components.virtual_layer.const import (
    ATTR_DEVICE_ATTRIBUTES,
    ATTR_DEVICE_ID,
    ATTR_DEVICES,
    ATTR_ENTITY_KEY,
    ATTR_GROUP_NAME,
    ATTR_UNIQUE_ID,
    ATTR_VERSION,
    CONF_ATTRIBUTE,
    CONF_ATTRIBUTE_SOURCES,
    CONF_ATTRIBUTE_TEMPLATES,
    CONF_ATTRIBUTES,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_AUTO_HELPER,
    CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID,
    CONF_COMMAND_ACTIONS,
    CONF_EVENT_HOOKS,
    CONF_ICON_TEMPLATE,
    CONF_INITIAL_AVAILABILITY,
    CONF_INITIAL_VALUE,
    CONF_MAX,
    CONF_MIN,
    CONF_NAME,
    CONF_NATIVE_TEMPLATES,
    CONF_PERSISTENT,
    CONF_POLYGON_TRACKER_RULES,
    CONF_POLYGONAL_ZONE,
    CONF_PULL_INTERVAL,
    CONF_SOURCE_ENTITIES,
    CONF_TEMPLATE_SOURCES,
    CONF_VALUE_TEMPLATE,
)

pytestmark = pytest.mark.unit


async def test_utility_meter_previous_month_companion_is_grouped(hass, tmp_path, monkeypatch):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    monkeypatch.setattr(cfg_module, "default_meta_file", lambda hass: str(tmp_path / "meter.meta.json"))
    entry = MockConfigEntry(domain="virtual_layer", data={ATTR_GROUP_NAME: "meter"})
    entry.add_to_hass(hass)
    cfg = BlendedCfg(hass, {ATTR_GROUP_NAME: "meter"}, {
        ATTR_DEVICES: {"Energy": [{
            CONF_PLATFORM: "sensor", CONF_NAME: "Billing", ATTR_ENTITY_ID: "sensor.billing",
            ATTR_ENTITY_KEY: "billing", CONF_INITIAL_VALUE: "0", CONF_INITIAL_AVAILABILITY: True,
            CONF_PERSISTENT: True, "utility_meter_enabled": True,
            "utility_meter_compare_previous_month": True,
            CONF_UNIT_OF_MEASUREMENT: "kWh", "class": "energy",
            CONF_SOURCE_ENTITIES: ["sensor.energy"],
        }]},
    }, config_entry=entry)
    await cfg.async_load()
    parent = next(item for item in cfg.entities["sensor"] if item[ATTR_ENTITY_ID] == "sensor.billing")
    companion = next(item for item in cfg.entities["sensor"]
                     if item[ATTR_ENTITY_ID] == "sensor.billing_last_month_same_time")
    assert companion[ATTR_DEVICE_ID] == parent[ATTR_DEVICE_ID]
    assert companion[ATTR_UNIQUE_ID] == parent[ATTR_UNIQUE_ID] + ".virtual_layer_diagnostic.last_month_same_time"
    assert companion[CONF_UNIT_OF_MEASUREMENT] == "kWh"
    assert "last_month_same_time_usage" in companion[CONF_VALUE_TEMPLATE]


async def test_air_quality_bridge_sensor_is_categorical_and_grouped(hass, tmp_path, monkeypatch):
    from homeassistant.helpers.template import Template
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    monkeypatch.setattr(cfg_module, "default_meta_file", lambda hass: str(tmp_path / "air_quality.meta.json"))
    entry = MockConfigEntry(domain="virtual_layer", data={ATTR_GROUP_NAME: "aq_bridge"})
    entry.add_to_hass(hass)

    cfg = BlendedCfg(hass, {ATTR_GROUP_NAME: "aq_bridge"}, {
        ATTR_DEVICES: {"Air Device": [{
            CONF_PLATFORM: "air_quality", CONF_NAME: "Living",
            ATTR_ENTITY_ID: "air_quality.living", ATTR_ENTITY_KEY: "aq-key",
            CONF_INITIAL_VALUE: "unknown", CONF_INITIAL_AVAILABILITY: True,
            CONF_PERSISTENT: False,
        }]},
    }, config_entry=entry)
    await cfg.async_load()
    parent = cfg.entities["air_quality"][0]
    bridge = next(item for item in cfg.entities["sensor"]
                  if item.get(CONF_ATTRIBUTES, {}).get("sensor_type") == "matter_air_quality")
    assert bridge[ATTR_ENTITY_ID] == "sensor.living_air_quality"
    assert bridge[ATTR_DEVICE_ID] == parent[ATTR_DEVICE_ID]
    assert bridge[ATTR_UNIQUE_ID] == parent[ATTR_UNIQUE_ID] + ".virtual_layer_diagnostic.air_quality"
    assert "device_class" not in bridge
    assert "unit_of_measurement" not in bridge
    assert "state_class" not in bridge
    helper = Template(bridge[CONF_VALUE_TEMPLATE], hass)
    for grade in ("good", "fair", "moderate", "poor", "very_poor", "extremely_poor", "unknown"):
        hass.states.async_set(parent[ATTR_ENTITY_ID], grade)
        assert helper.async_render() == grade
    for value in ("0", "6", "35", "unavailable", "bad"):
        hass.states.async_set(parent[ATTR_ENTITY_ID], value)
        assert helper.async_render() == "unknown"


@pytest.mark.parametrize("value", [None, "-", True, False, 1.5, 2**63, float("inf"), [], {}])
def test_stored_invalid_interval_disables_polling(value):
    entity = _normalize_common_entity_config(
        {CONF_PLATFORM: "sensor", CONF_PULL_INTERVAL: value}, "Device", 0,
    )
    assert entity[CONF_PULL_INTERVAL] == 0


@pytest.mark.parametrize("value", [None, "-", 42, [], {"icon": "mdi:test"}])
def test_stored_invalid_icon_is_ignored(value):
    entity = _normalize_common_entity_config(
        {CONF_PLATFORM: "sensor", "icon": value}, "Device", 0,
    )
    assert "icon" not in entity


def test_stored_generated_availability_allows_partial_source_recovery():
    sources = ["sensor.office_temperature", "sensor.hall_temperature"]
    legacy_template = (
        "{{ states('sensor.office_temperature') not in ['unknown', 'unavailable'] "
        "and states('sensor.hall_temperature') not in ['unknown', 'unavailable'] }}"
    )

    entity = _normalize_common_entity_config(
        {
            CONF_PLATFORM: "sensor",
            CONF_SOURCE_ENTITIES: sources,
            CONF_AVAILABILITY_TEMPLATE: legacy_template,
            CONF_AUTO_HELPER: {CONF_AVAILABILITY_TEMPLATE: legacy_template},
        },
        "Device",
        0,
    )

    assert " or " in entity[CONF_AVAILABILITY_TEMPLATE]
    assert " and " not in entity[CONF_AVAILABILITY_TEMPLATE]
    assert entity[CONF_AUTO_HELPER][CONF_AVAILABILITY_TEMPLATE] == (
        entity[CONF_AVAILABILITY_TEMPLATE]
    )


def test_make_entity_id_uses_the_domain_prefix_for_prefixed_names():
    assert _make_entity_id("sensor", "+Kitchen Temperature") == (
        "sensor.kitchen_temperature"
    )


def test_make_entity_id_uses_the_domain_prefix_for_ui_names():
    assert _make_entity_id("sensor", "Kitchen Temperature") == (
        "sensor.kitchen_temperature"
    )


def test_make_entity_id_repairs_an_empty_object_id():
    assert _make_entity_id("switch", "+") == "switch.virtual_entity"


@pytest.mark.asyncio
async def test_json_storage_recovers_legacy_non_finite_numbers(tmp_path):
    storage_file = tmp_path / "legacy.json"
    storage_file.write_text(
        '{"valid": 1, "nan": NaN, "positive": Infinity, "negative": -Infinity}',
        encoding="utf-8",
    )

    assert await _async_load_json(str(storage_file)) == {
        "valid": 1,
        "nan": None,
        "positive": None,
        "negative": None,
    }

    with pytest.raises(ValueError):
        await _async_save_json(str(storage_file), {"bad": float("nan")})
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.asyncio
async def test_json_storage_ignores_integer_too_large_for_python_decoder(tmp_path):
    storage_file = tmp_path / "damaged.json"
    storage_file.write_text(
        '{"too_large": ' + ("1" * 5000) + "}",
        encoding="utf-8",
    )

    assert await _async_load_json(str(storage_file)) == {}


@pytest.mark.asyncio
async def test_json_storage_rejects_oversized_metadata_without_unbounded_read(
    tmp_path,
    monkeypatch,
):
    storage_file = tmp_path / "oversized.json"
    storage_file.write_bytes(b'{"padding":"' + b"x" * 32 + b'"}')
    monkeypatch.setattr(cfg_module, "MAX_METADATA_BYTES", 16)

    assert await _async_load_json(str(storage_file)) == {}


@pytest.mark.asyncio
async def test_json_storage_does_not_write_a_file_the_loader_will_reject(
    tmp_path,
    monkeypatch,
):
    storage_file = tmp_path / "metadata.json"
    storage_file.write_text('{"previous": true}', encoding="utf-8")
    monkeypatch.setattr(cfg_module, "MAX_METADATA_BYTES", 32)

    with pytest.raises(ValueError, match="too large"):
        await _async_save_json(
            str(storage_file),
            {"padding": "x" * 64},
        )

    assert json.loads(storage_file.read_text(encoding="utf-8")) == {
        "previous": True,
    }
    assert not list(tmp_path.glob("metadata.json.*.tmp"))


def test_stored_entity_normalization_sanitizes_non_finite_values():
    normalized = _normalize_common_entity_config(
        {
            CONF_PLATFORM: "number",
            CONF_NAME: "Damaged number",
            CONF_INITIAL_VALUE: float("nan"),
            CONF_MIN: True,
            CONF_MAX: float("inf"),
            CONF_ATTRIBUTES: {
                " nested ": [1, float("-inf")],
                ATTR_RESTORED: True,
                "access_token": "stale-token",
                "entity_picture": "/api/camera_proxy/camera.source",
                10: "invalid key",
            },
            CONF_ATTRIBUTE_SOURCES: {
                "battery": "sensor.source.battery_level",
                "access_token": "camera.source.access_token",
                "entity_picture": "camera.source.entity_picture",
            },
            CONF_ATTRIBUTE_TEMPLATES: {
                " summary ": "{{ 1 }}",
                "summary": "{{ 2 }}",
                "max": "{{ <LegacyLimit.MAX: 100> }}",
                "invalid": {"not": "jinja"},
                ATTR_RESTORED: "{{ <RestoredState> }}",
                "access_token": "{{ <rotating-token> }}",
                "entity_picture": "{{ <tokenized-picture> }}",
                ATTR_ENTITY_ID: "{{ 'blocked' }}",
            },
            CONF_NATIVE_TEMPLATES: {
                " hvac_action ": "{{ <HVACAction.HEATING: 'heating'> }}",
            },
            CONF_VALUE_TEMPLATE: "{{ <LegacyMode.ACTIVE: 'active'> }}",
            CONF_AVAILABILITY_TEMPLATE: "{{ <LegacyFlag.YES: True> }}",
            CONF_ICON_TEMPLATE: "{{ <LegacyIcon.HOME: 'mdi:home'> }}",
            CONF_COMMAND_ACTIONS: {
                "set_native_value": [{
                    "variables": {
                        "legacy": "{{ <LegacyLimit.MAX: 100> }}",
                    },
                }],
            },
            CONF_POLYGONAL_ZONE: {
                CONF_POLYGON_TRACKER_RULES: {
                    "device_tracker.phone": {
                        "condition_template": "{{ <LegacyFlag.YES: True> }}",
                    },
                },
            },
            CONF_EVENT_HOOKS: [{
                "trigger": "event",
                "event_type": "virtual_layer_update",
                "debounce": float("inf"),
                CONF_ATTRIBUTES: {
                    "safe": "ready",
                    "access_token": "stale-token",
                },
                CONF_ATTRIBUTE_TEMPLATES: {
                    "detail": "{{ trigger.event.event_type }}",
                    "legacy": "{{ <LegacyMode.ACTIVE: 'active'> }}",
                    "entity_picture": "{{ <tokenized-picture> }}",
                },
                CONF_VALUE_TEMPLATE: "{{ <LegacyMode.ACTIVE: 'active'> }}",
                CONF_AVAILABILITY_TEMPLATE: "{{ <LegacyFlag.YES: True> }}",
            }],
            CONF_PULL_INTERVAL: True,
        },
        "Damaged Device",
        0,
    )

    assert normalized[CONF_INITIAL_VALUE] == "unknown"
    assert normalized[CONF_MIN] == 0
    assert normalized[CONF_MAX] == 100
    assert normalized[CONF_ATTRIBUTES] == {"nested": [1, None]}
    assert normalized[CONF_ATTRIBUTE_SOURCES] == {
        "battery": {
            ATTR_ENTITY_ID: "sensor.source",
            CONF_ATTRIBUTE: "battery_level",
        }
    }
    assert normalized[CONF_ATTRIBUTE_TEMPLATES] == {
        "summary": "{{ 1 }}",
        "max": "{{ 100 }}",
    }
    assert normalized[CONF_NATIVE_TEMPLATES] == {
        "hvac_action": "{{ 'heating' }}",
    }
    assert normalized[CONF_VALUE_TEMPLATE] == "{{ 'active' }}"
    assert normalized[CONF_AVAILABILITY_TEMPLATE] == "{{ True }}"
    assert normalized[CONF_ICON_TEMPLATE] == "{{ 'mdi:home' }}"
    assert normalized[CONF_COMMAND_ACTIONS]["set_native_value"][0]["variables"] == {
        "legacy": "{{ 100 }}",
    }
    assert normalized[CONF_POLYGONAL_ZONE][CONF_POLYGON_TRACKER_RULES][
        "device_tracker.phone"
    ]["condition_template"] == "{{ True }}"
    assert normalized[CONF_EVENT_HOOKS] == [{
        "trigger": "event",
        "event_type": "virtual_layer_update",
        CONF_ATTRIBUTES: {"safe": "ready"},
        CONF_ATTRIBUTE_TEMPLATES: {
            "detail": "{{ trigger.event.event_type }}",
            "legacy": "{{ 'active' }}",
        },
        CONF_VALUE_TEMPLATE: "{{ 'active' }}",
        CONF_AVAILABILITY_TEMPLATE: "{{ True }}",
    }]
    assert normalized[CONF_PULL_INTERVAL] == 0


def test_stored_config_sanitizes_integers_outside_home_assistant_json_range():
    oversized = 10**10000
    normalized = _normalize_common_entity_config(
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Damaged sensor",
            CONF_INITIAL_VALUE: oversized,
            CONF_ATTRIBUTES: {"oversized": oversized},
        },
        "Damaged Device",
        0,
    )

    assert normalized[CONF_INITIAL_VALUE] == "unknown"
    assert normalized[CONF_ATTRIBUTES] == {"oversized": None}

    device = _device_config_for_key(
        "Damaged Device",
        {"Damaged Device": {ATTR_DEVICE_ID: oversized, CONF_NAME: oversized}},
    )
    assert device[ATTR_DEVICE_ID] == "Damaged Device"
    assert device[CONF_NAME] == "Damaged Device"

    boolean_device = _device_config_for_key(
        "Boolean Device",
        {"Boolean Device": {ATTR_DEVICE_ID: True, CONF_NAME: False}},
    )
    assert boolean_device[ATTR_DEVICE_ID] == "Boolean Device"
    assert boolean_device[CONF_NAME] == "Boolean Device"


def test_stored_config_sanitizes_recursive_and_excessively_deep_values():
    recursive = {}
    recursive["self"] = recursive
    deeply_nested = "leaf"
    for _ in range(150):
        deeply_nested = [deeply_nested]

    normalized = _normalize_common_entity_config(
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Damaged sensor",
            CONF_ATTRIBUTES: {
                "recursive": recursive,
                "deep": deeply_nested,
                "healthy": {"nested": True},
            },
        },
        "Damaged Device",
        0,
    )

    assert normalized[CONF_ATTRIBUTES]["recursive"] == {"self": None}
    assert normalized[CONF_ATTRIBUTES]["healthy"] == {"nested": True}
    value = normalized[CONF_ATTRIBUTES]["deep"]
    depth = 0
    while isinstance(value, list):
        value = value[0]
        depth += 1
    assert value is None
    assert 0 < depth <= 101


@pytest.mark.asyncio
async def test_atomic_json_save_keeps_previous_file_when_replace_fails(tmp_path, monkeypatch):
    file_name = tmp_path / "metadata.json"
    file_name.write_text('{"previous": true}')

    async def fail_replace(_source, _target):
        raise OSError("replace failed")

    monkeypatch.setattr("custom_components.virtual_layer.cfg.aiofiles.os.replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        await _async_save_json(str(file_name), {"next": True})

    assert json.loads(file_name.read_text()) == {"previous": True}
    assert not list(tmp_path.glob("metadata.json.*.tmp"))


@pytest.mark.asyncio
async def test_rename_meta_data_preserves_identity_and_unrelated_groups(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({
        ATTR_VERSION: 99,
        ATTR_DEVICES: {
            "old": {"entity-key": {ATTR_UNIQUE_ID: "stable-unique"}},
            "other": {"other-key": {ATTR_UNIQUE_ID: "other-unique"}},
        },
        "future_field": {"keep": True},
    }))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    await _rename_meta_data(hass, "old", "new")

    saved = json.loads(meta_file.read_text())
    assert saved[ATTR_VERSION] == 1
    assert "old" not in saved[ATTR_DEVICES]
    assert saved[ATTR_DEVICES]["new"]["entity-key"][ATTR_UNIQUE_ID] == "stable-unique"
    assert saved[ATTR_DEVICES]["other"]["other-key"][ATTR_UNIQUE_ID] == "other-unique"
    assert saved["future_field"] == {"keep": True}


@pytest.mark.asyncio
async def test_blended_cfg_does_not_reuse_legacy_meta_with_wrong_domain(hass, tmp_path, monkeypatch):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({
        ATTR_VERSION: 1,
        ATTR_DEVICES: {
            "ui": {
                "Virtual Entity": {
                    ATTR_UNIQUE_ID: "lock-unique",
                    ATTR_ENTITY_ID: "lock.ee12",
                    ATTR_DEVICE_ID: "Virtual Device",
                },
            },
        },
    }))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "Virtual Device": [
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "Virtual Entity",
                        ATTR_ENTITY_KEY: "sensor-key",
                        CONF_INITIAL_VALUE: "unknown",
                        CONF_INITIAL_AVAILABILITY: True,
                        CONF_PERSISTENT: True,
                    },
                    {
                        CONF_PLATFORM: "lock",
                        CONF_NAME: "Virtual Entity",
                        ATTR_ENTITY_KEY: "lock-key",
                        CONF_INITIAL_VALUE: "unknown",
                        CONF_INITIAL_AVAILABILITY: True,
                        CONF_PERSISTENT: True,
                    },
                ],
            },
        },
    )

    await cfg.async_load()

    assert cfg.entities["sensor"][0][ATTR_ENTITY_ID] == "sensor.virtual_entity"
    assert cfg.entities["lock"][0][ATTR_ENTITY_ID] == "lock.ee12"
    assert cfg.entities["lock"][0][ATTR_UNIQUE_ID] == "lock-unique"


@pytest.mark.asyncio
async def test_blended_cfg_preserves_identity_when_entity_is_renamed(hass, tmp_path, monkeypatch):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({
        ATTR_VERSION: 1,
        ATTR_DEVICES: {
            "ui": {
                "stable-key": {
                    ATTR_UNIQUE_ID: "stable-unique",
                    ATTR_ENTITY_ID: "sensor.washer_phase",
                    ATTR_DEVICE_ID: "Laundry",
                    CONF_NAME: "Washer Phase",
                    CONF_PLATFORM: "sensor",
                },
            },
        },
    }))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "Laundry": [
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "Washer Status",
                        ATTR_ENTITY_KEY: "stable-key",
                        CONF_INITIAL_VALUE: "running",
                        CONF_INITIAL_AVAILABILITY: True,
                        CONF_PERSISTENT: True,
                    },
                ],
            },
        },
    )

    await cfg.async_load()

    entity = cfg.entities["sensor"][0]
    assert entity[ATTR_UNIQUE_ID] == "stable-unique"
    assert entity[ATTR_ENTITY_ID] == "sensor.washer_phase"
    assert entity[CONF_NAME] == "Washer Status"


@pytest.mark.asyncio
async def test_blended_cfg_keeps_same_name_devices_separate_by_id(
    hass, tmp_path, monkeypatch
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({ATTR_VERSION: 1, ATTR_DEVICES: {}}))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "washer-1": [{CONF_PLATFORM: "sensor", CONF_NAME: "Power"}],
                "washer-2": [{CONF_PLATFORM: "sensor", CONF_NAME: "Energy"}],
            },
            ATTR_DEVICE_ATTRIBUTES: {
                "washer-1": {ATTR_DEVICE_ID: "washer-1", CONF_NAME: "Washer"},
                "washer-2": {ATTR_DEVICE_ID: "washer-2", CONF_NAME: "Washer"},
            },
        },
    )

    await cfg.async_load()

    assert [device[ATTR_DEVICE_ID] for device in cfg.devices] == [
        "washer-1",
        "washer-2",
    ]
    assert [device[CONF_NAME] for device in cfg.devices] == ["Washer", "Washer"]
    assert {entity[ATTR_DEVICE_ID] for entity in cfg.entities["sensor"]} == {
        "washer-1",
        "washer-2",
    }


@pytest.mark.asyncio
async def test_delete_meta_data_is_idempotent(hass, tmp_path, monkeypatch):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({ATTR_VERSION: 1, ATTR_DEVICES: {}}))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    await _delete_meta_data(hass, "missing")

    assert json.loads(meta_file.read_text()) == {ATTR_VERSION: 1, ATTR_DEVICES: {}}


@pytest.mark.asyncio
async def test_delete_meta_data_recovers_from_invalid_storage_payload(hass, tmp_path, monkeypatch):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps(["old", "bad", "shape"]))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    await _delete_meta_data(hass, "ui")

    assert json.loads(meta_file.read_text()) == {ATTR_VERSION: 1, ATTR_DEVICES: {}}


@pytest.mark.asyncio
async def test_blended_cfg_skips_invalid_stored_options_so_entry_can_still_load(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({
        ATTR_VERSION: 99,
        ATTR_DEVICES: {
            "ui": {
                "bad-meta": "not a dict",
                "orphan-key": {
                    ATTR_ENTITY_ID: "sensor.orphan",
                    ATTR_DEVICE_ID: "orphan-device",
                },
            },
        },
        "future_field": {"kept": True},
    }))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "Bad Device": "not a list",
                "Mixed Device": [
                    "not a dict",
                    {CONF_NAME: "No Platform"},
                    {CONF_PLATFORM: "unsupported_domain", CONF_NAME: "Unsupported"},
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "Good Sensor",
                        CONF_INITIAL_VALUE: "ok",
                        CONF_INITIAL_AVAILABILITY: True,
                        CONF_PERSISTENT: True,
                    },
                ],
            },
            ATTR_DEVICE_ATTRIBUTES: "not a dict",
        },
    )

    await cfg.async_load()

    assert cfg.entities["sensor"][0][CONF_NAME] == "Good Sensor"
    assert cfg.entities["sensor"][0][ATTR_ENTITY_ID] == "sensor.good_sensor"
    assert "orphan-key" in cfg.orphaned_entities
    saved = json.loads(meta_file.read_text())
    assert saved["future_field"] == {"kept": True}
    assert saved[ATTR_VERSION] == 1


@pytest.mark.asyncio
async def test_blended_cfg_normalizes_malformed_common_entity_fields(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "Damaged Device": [{
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Damaged Sensor",
                    CONF_INITIAL_VALUE: {"bad": "shape"},
                    CONF_INITIAL_AVAILABILITY: "not-a-boolean",
                    CONF_PERSISTENT: "not-a-boolean",
                    CONF_ATTRIBUTES: ["bad"],
                    CONF_ATTRIBUTE_SOURCES: "bad",
                    CONF_ATTRIBUTE_TEMPLATES: 3,
                    CONF_NATIVE_TEMPLATES: {
                        "fan_modes": "{{ ['auto'] }}",
                        " fan_modes ": "{{ ['duplicate'] }}",
                        "_private": "{{ true }}",
                        ATTR_ENTITY_ID: "{{ 'sensor.hijack' }}",
                        "bad_value": ["not", "a", "template"],
                    },
                    CONF_COMMAND_ACTIONS: {
                        "turn_on": [{"delay": 0}],
                        "bad-name": [{"delay": 0}],
                        "turn_off": [],
                        "toggle": {"sequence": [{"delay": 0}], "extra": True},
                    },
                    CONF_TEMPLATE_SOURCES: None,
                    CONF_SOURCE_ENTITIES: ["sensor.valid", "invalid"],
                    CONF_PULL_INTERVAL: -30,
                    CONF_VALUE_TEMPLATE: {"bad": "template"},
                    CONF_AVAILABILITY_TEMPLATE: ["bad"],
                    CONF_ICON_TEMPLATE: ["bad"],
                    CONF_EVENT_HOOKS: {
                        "valid event": {
                            "trigger": "event",
                            "event_type": "virtual_layer_recovered",
                            "event_data": "bad",
                            "debounce": "2.5",
                            "refresh": "yes",
                        },
                        "valid state": {
                            "trigger": "state",
                            "entity_ids": ["invalid", "sensor.valid", "sensor.valid"],
                            "attributes_changed": ["mode", ""],
                            CONF_ATTRIBUTE_TEMPLATES: {
                                "copied": "{{ trigger.to }}",
                                " copied ": "{{ 'duplicate' }}",
                                "bad": {"not": "jinja"},
                                ATTR_ENTITY_ID: "blocked",
                            },
                        },
                        "missing source": {"trigger": "state"},
                        "bad item": "invalid",
                    },
                }],
            },
            ATTR_DEVICE_ATTRIBUTES: {
                "Damaged Device": {
                    ATTR_DEVICE_ID: ["bad"],
                    CONF_NAME: {"bad": "name"},
                },
            },
        },
    )

    await cfg.async_load()

    entity = cfg.entities["sensor"][0]
    assert entity[CONF_INITIAL_VALUE] == "unknown"
    assert entity[CONF_INITIAL_AVAILABILITY] is True
    assert entity[CONF_PERSISTENT] is True
    assert entity[CONF_ATTRIBUTES] == {}
    assert entity[CONF_ATTRIBUTE_SOURCES] == {}
    assert entity[CONF_ATTRIBUTE_TEMPLATES] == {}
    assert entity[CONF_NATIVE_TEMPLATES] == {
        "fan_modes": "{{ ['auto'] }}",
    }
    assert entity[CONF_COMMAND_ACTIONS] == {}
    assert entity[CONF_TEMPLATE_SOURCES] == {}
    assert entity[CONF_SOURCE_ENTITIES] == ["sensor.valid"]
    assert entity[CONF_PULL_INTERVAL] == 0
    assert CONF_VALUE_TEMPLATE not in entity
    assert CONF_AVAILABILITY_TEMPLATE not in entity
    assert CONF_ICON_TEMPLATE not in entity
    assert entity[CONF_EVENT_HOOKS] == [
        {
            "trigger": "event",
            "event_type": "virtual_layer_recovered",
            "name": "valid event",
            "debounce": 2.5,
            "refresh": True,
        },
        {
            "trigger": "state",
            ATTR_ENTITY_ID: ["sensor.valid"],
            CONF_ATTRIBUTE: ["mode"],
            CONF_ATTRIBUTE_TEMPLATES: {"copied": "{{ trigger.to }}"},
            "name": "valid state",
        },
    ]
    assert entity[ATTR_DEVICE_ID] == "Damaged Device"


@pytest.mark.asyncio
async def test_blended_cfg_drops_malformed_nested_source_references(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Device": [{
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Recovered Sensor",
            CONF_ATTRIBUTE_SOURCES: {
                "battery": "sensor.remote.battery_level",
                "broken": {ATTR_ENTITY_ID: ["sensor.remote"], CONF_ATTRIBUTE: "state"},
            },
            CONF_TEMPLATE_SOURCES: {
                "source": "sensor.remote",
                "broken": {ATTR_ENTITY_ID: 3, CONF_ATTRIBUTE: "state"},
                "missing_attribute": {ATTR_ENTITY_ID: "sensor.remote", CONF_ATTRIBUTE: None},
            },
        }]}},
    )

    await cfg.async_load()

    entity = cfg.entities["sensor"][0]
    assert entity[CONF_ATTRIBUTE_SOURCES] == {
        "battery": {ATTR_ENTITY_ID: "sensor.remote", CONF_ATTRIBUTE: "battery_level"},
    }
    assert entity[CONF_TEMPLATE_SOURCES] == {
        "source": {ATTR_ENTITY_ID: "sensor.remote", CONF_ATTRIBUTE: "state"},
    }


@pytest.mark.asyncio
async def test_blended_cfg_repairs_legacy_number_range(hass, tmp_path, monkeypatch):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Meter": [{
            CONF_PLATFORM: "number",
            CONF_NAME: "Legacy Meter",
            CONF_MIN: "not-a-number",
            CONF_MAX: -1,
        }]}},
    )

    await cfg.async_load()

    entity = cfg.entities["number"][0]
    assert entity[CONF_MIN] == 0.0
    assert entity[CONF_MAX] == 100.0


@pytest.mark.asyncio
async def test_blended_cfg_skips_invalid_domain_entity_but_keeps_repair_metadata(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Mixed Device": [
            {
                CONF_PLATFORM: "sensor",
                CONF_NAME: "Healthy Sensor",
                ATTR_ENTITY_KEY: "healthy",
                CONF_INITIAL_VALUE: "12",
            },
            {
                CONF_PLATFORM: "camera",
                CONF_NAME: "Broken Camera",
                ATTR_ENTITY_KEY: "broken",
                # Camera requires a string stream source; this simulates a
                # stale stored data after a schema change.
                "stream_source": {"unexpected": "shape"},
            },
        ]}},
    )

    await cfg.async_load()

    assert [entity[CONF_NAME] for entity in cfg.entities["sensor"]] == [
        "Healthy Sensor",
    ]
    assert "camera" not in cfg.entities
    saved_metadata = json.loads(meta_file.read_text())[ATTR_DEVICES]["ui"]
    assert "broken" in saved_metadata


@pytest.mark.asyncio
async def test_blended_cfg_migrates_legacy_domain_attributes_before_validation(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"HVAC": [{
            CONF_PLATFORM: "climate",
            CONF_NAME: "Legacy Climate",
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": ["off", "cool"],
            "fan_modes": [],
            "fan_mode": "",
            CONF_ATTRIBUTES: {
                "fan_modes": ["auto", "turbo"],
                "fan_mode": "auto",
                "supported_features": 441,
                "vendor": "preserved",
            },
        }]}},
    )

    await cfg.async_load()

    entity = cfg.entities["climate"][0]
    assert entity["fan_modes"] == ["auto", "turbo"]
    assert entity["fan_mode"] == "auto"
    assert entity[CONF_ATTRIBUTES] == {"vendor": "preserved"}


@pytest.mark.asyncio
async def test_blended_cfg_loads_boiler_climate_with_persisted_room_sensor(
    hass,
    tmp_path,
    monkeypatch,
):
    """A boiler climate must remain available to bridges after a restart."""
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Boiler": [{
            CONF_PLATFORM: "climate",
            CONF_NAME: "Virtual Boiler",
            CONF_INITIAL_VALUE: "off",
            "hvac_modes": ["off", "heat"],
            CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID: "sensor.boiler_room_temperature",
        }]}},
    )

    await cfg.async_load()

    assert cfg.entities["climate"][0][
        CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID
    ] == ["sensor.boiler_room_temperature"]


@pytest.mark.asyncio
async def test_blended_cfg_repairs_corrupt_identity_fields(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text(json.dumps({
        ATTR_VERSION: 1,
        ATTR_DEVICES: {
            "ui": {
                "stable-key": {
                    ATTR_UNIQUE_ID: ["not", "hashable"],
                    ATTR_ENTITY_ID: "sensor",
                    ATTR_DEVICE_ID: "old-device",
                },
            },
        },
    }))
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Device": [{
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Healthy Identity",
            ATTR_ENTITY_KEY: "stable-key",
            ATTR_ENTITY_ID: "sensor",
        }]}},
    )

    await cfg.async_load()

    entity = cfg.entities["sensor"][0]
    assert entity[ATTR_ENTITY_ID] == "sensor.healthy_identity"
    assert isinstance(entity[ATTR_UNIQUE_ID], str)
    assert entity[ATTR_UNIQUE_ID]


@pytest.mark.asyncio
async def test_blended_cfg_repairs_duplicate_and_non_string_entity_keys(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {ATTR_DEVICES: {"Device": [
            {CONF_PLATFORM: "sensor", CONF_NAME: "One", ATTR_ENTITY_KEY: "duplicate"},
            {CONF_PLATFORM: "sensor", CONF_NAME: "Two", ATTR_ENTITY_KEY: "duplicate"},
            {CONF_PLATFORM: "sensor", CONF_NAME: "Three", ATTR_ENTITY_KEY: ["bad"]},
        ]}},
    )

    await cfg.async_load()

    primary_entities = [
        entity
        for entity in cfg.entities["sensor"]
        if ".virtual_layer_diagnostic." not in entity[ATTR_UNIQUE_ID]
    ]
    assert len({entity[ATTR_UNIQUE_ID] for entity in primary_entities}) == 3
    saved_metadata = json.loads(meta_file.read_text())[ATTR_DEVICES]["ui"]
    assert len(saved_metadata) == 3


@pytest.mark.asyncio
async def test_blended_cfg_applies_domain_validator_to_stored_entities(
    hass,
    tmp_path,
    monkeypatch,
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )
    cfg = BlendedCfg(
        hass,
        {ATTR_GROUP_NAME: "ui"},
        {
            ATTR_DEVICES: {
                "Updates": [{
                    CONF_PLATFORM: "update",
                    CONF_NAME: "Damaged Update",
                    CONF_INITIAL_VALUE: "1.0.0",
                    "update_percentage": 150,
                }],
            },
        },
    )

    await cfg.async_load()

    assert "update" not in cfg.entities
    assert cfg.devices[0][CONF_NAME] == "Updates"
    assert json.loads(meta_file.read_text())[ATTR_DEVICES]["ui"]


@pytest.mark.asyncio
async def test_metadata_rewrite_preserves_an_unreadable_file(hass, tmp_path, monkeypatch):
    """A damaged shared metadata file must not be silently replaced."""
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text('{"devices": {"other": ', encoding="utf-8")
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    await _rename_meta_data(hass, "old", "new")

    preserved = list(tmp_path.glob("virtual_layer.meta.json.corrupt-*"))
    assert len(preserved) == 1
    assert preserved[0].read_text(encoding="utf-8") == '{"devices": {"other": '


@pytest.mark.asyncio
async def test_metadata_rewrite_is_skipped_when_unreadable_file_cannot_move(
    hass, tmp_path, monkeypatch
):
    meta_file = tmp_path / "virtual_layer.meta.json"
    meta_file.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(
        "custom_components.virtual_layer.cfg.default_meta_file",
        lambda _hass: str(meta_file),
    )

    async def fail_replace(*_args):
        raise OSError("read-only")

    monkeypatch.setattr("custom_components.virtual_layer.cfg.aiofiles.os.replace", fail_replace)

    await _delete_meta_data(hass, "group")

    assert meta_file.read_text(encoding="utf-8") == "not json"
