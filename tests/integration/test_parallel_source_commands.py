"""One slow member must not delay commands to the other sources."""

import asyncio
import json

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.virtual_layer.config_flow import _source_command_actions
from custom_components.virtual_layer.fan import FAN_SCHEMA, VirtualFan
from custom_components.virtual_layer.mode_commands import parallel_source_sequence

SOURCES = ["fan.a", "fan.b", "fan.c"]


def leaf(source, service="fan.set_percentage", data="{{ command_data }}"):
    return {"action": service, "target": {"entity_id": source}, "data": data}


@pytest.mark.parametrize("sequence", [
    [leaf("fan.a")],
    [leaf("fan.a"), {"delay": 1}, leaf("fan.b")],
    [leaf("fan.a"), leaf("fan.b", data={"percentage": 50})],
    [leaf("fan.a"), leaf("switch.other", "switch.turn_on")],
    [leaf("fan.a"), leaf(["fan.b", "fan.c"])],
])
def test_authored_sequences_keep_their_order(sequence):
    assert parallel_source_sequence(sequence, "fan", SOURCES) is sequence


def test_steps_of_one_source_stay_ordered():
    first, second, other = leaf("fan.a", "fan.set_preset_mode"), leaf("fan.a"), leaf("fan.b")
    assert parallel_source_sequence([first, second, other], "fan", SOURCES) == [
        {"parallel": [{"sequence": [first, second]}, {"sequence": [other]}]}
    ]


@pytest.mark.parametrize("command,kwargs,generated", [
    ("set_percentage", {"percentage": 66}, True),
    ("set_preset_mode", {"preset_mode": "auto"}, True),
    ("set_preset_mode", {"preset_mode": "auto"}, False),
])
@pytest.mark.parametrize("first_fails", [False, True])
async def test_slow_or_failing_first_fan_does_not_block_others(
    hass, command, kwargs, generated, first_fails
):
    for source in SOURCES:
        hass.states.async_set(source, "on", {
            "percentage": 33, "percentage_step": 33.33, "preset_mode": "manual",
            "preset_modes": ["auto", "manual"], "supported_features": 57,
        })
    actions = _source_command_actions("fan", SOURCES, [hass.states.get(item) for item in SOURCES])
    assert command in actions
    fan = VirtualFan(FAN_SCHEMA({
        "name": "Fan", "entity_id": "fan.group", "source_entities": SOURCES,
        "speed_count": 3, "modes": ["auto", "manual"],
        **({
            "command_actions": actions,
            "auto_helper": {"command_actions_json": json.dumps(actions)},
        } if generated else {}),
    }), False)
    fan.hass = hass
    fan.entity_id = "fan.group"
    fan._create_state(fan._config)
    fan.async_write_ha_state = lambda: None

    release, reached = asyncio.Event(), []

    async def handler(call):
        target = call.data["entity_id"]
        target = target[0] if isinstance(target, list) else target
        reached.append(target)
        if target == "fan.a":
            await release.wait()
            if first_fails:
                raise HomeAssistantError("offline")

    for service in ("set_percentage", "set_preset_mode", "turn_on"):
        hass.services.async_register("fan", service, handler)
    task = hass.async_create_task(getattr(fan, f"async_{command}")(**kwargs))
    for _ in range(50):
        await asyncio.sleep(0)
    assert set(reached) == set(SOURCES)
    release.set()
    if first_fails:
        with pytest.raises(HomeAssistantError, match="offline"):
            await task
    else:
        await task


async def test_user_edited_actions_wait_for_the_previous_source(hass):
    """Identical-looking steps without helper provenance keep their order."""
    fan = VirtualFan(FAN_SCHEMA({
        "name": "Fan", "entity_id": "fan.group", "source_entities": SOURCES, "speed_count": 3,
        "command_actions": {"set_percentage": [leaf("fan.a"), leaf("fan.b")]},
        "auto_helper": {"command_actions_json": json.dumps({"set_percentage": [leaf("fan.b"), leaf("fan.a")]})},
    }), False)
    fan.hass = hass
    fan.entity_id = "fan.group"
    fan._create_state(fan._config)
    fan.async_write_ha_state = lambda: None
    release, reached = asyncio.Event(), []

    async def handler(call):
        reached.extend(call.data["entity_id"])
        await release.wait()

    hass.services.async_register("fan", "set_percentage", handler)
    task = hass.async_create_task(fan.async_set_percentage(66))
    for _ in range(50):
        await asyncio.sleep(0)
    assert reached == ["fan.a"]
    release.set()
    await task
    assert reached == ["fan.a", "fan.b"]
