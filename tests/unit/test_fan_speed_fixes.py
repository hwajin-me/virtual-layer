"""Regression coverage for discrete fan speeds and source step extraction."""

from unittest.mock import Mock

import pytest

from custom_components.virtual_layer.fan import FAN_SCHEMA, VirtualFan
from custom_components.virtual_layer.fan_options import extract_fan_options


async def test_three_speed_cycle(hass):
    entity = VirtualFan(FAN_SCHEMA({"name": "Stepped fan", "speed_count": 3}), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity._schedule_state_update = Mock()

    assert entity.percentage == 0
    for expected in (33, 67, 100, 100):
        await entity.async_increase_speed()
        assert entity.percentage == expected
        assert entity.is_on
    for expected in (67, 33, 0, 0):
        await entity.async_decrease_speed()
        assert entity.percentage == expected
        assert entity.is_on == (expected > 0)


async def test_explicit_percentage_step(hass):
    entity = VirtualFan(FAN_SCHEMA({"name": "Continuous fan", "speed_count": 100}), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity._schedule_state_update = Mock()

    await entity.async_increase_speed(20)
    assert entity.percentage == 20
    await entity.async_decrease_speed(10)
    assert entity.percentage == 10


@pytest.mark.parametrize("step", [1e-320, 0.5, 1e300, float("nan"), float("inf")])
@pytest.mark.parametrize("has_speed", [False, True])
def test_invalid_percentage_step_uses_existing_default(step, has_speed):
    attributes = {"percentage_step": step}
    if has_speed:
        attributes["percentage"] = 67
    options, consumed = extract_fan_options(attributes)
    assert options.get("speed_count") == (100 if has_speed else None)
    assert "percentage_step" in consumed


@pytest.mark.parametrize("step, expected", [(1, 100), (100 / 3, 3), (100, 1)])
def test_valid_percentage_step(step, expected):
    options, _ = extract_fan_options({"percentage_step": step})
    assert options["speed_count"] == expected
