"""Control feedback must not wait for a slow source action."""
import asyncio
from unittest.mock import Mock

import pytest

from custom_components.virtual_layer.switch import SWITCH_SCHEMA, VirtualSwitch
from tests.unit.test_light_command_latency import make_light


def make_switch(hass, optimistic=True):
    hass.states.async_set("switch.source", "off")
    entity = VirtualSwitch(SWITCH_SCHEMA({
        "name": "Latency", "entity_id": "switch.latency", "initial_value": "off",
        "source_entities": ["switch.source"],
        "value_template": "{{ states('switch.source') }}",
        "command_actions": {"turn_on": {"sequence": [{"action": "test.slow"}],
                                          "optimistic": optimistic}},
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity.async_write_ha_state = Mock()
    entity._schedule_state_update = Mock()
    return entity


@pytest.mark.parametrize("optimistic", [True, False])
async def test_visible_before_slow_action_and_stale_echo(hass, optimistic):
    entity = make_switch(hass, optimistic)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(call):
        started.set()
        await release.wait()

    hass.services.async_register("test", "slow", slow)
    task = asyncio.create_task(entity.async_turn_on())
    await asyncio.wait_for(started.wait(), 1)
    try:
        assert entity.is_on is optimistic
        entity._apply_templates()
        assert entity.is_on is optimistic
    finally:
        release.set()
        await task
    assert entity.is_on is optimistic


async def test_action_error_rolls_back(hass):
    entity = make_switch(hass)

    async def fail(call):
        raise ValueError("rejected")

    hass.services.async_register("test", "slow", fail)
    with pytest.raises(ValueError):
        await entity.async_turn_on()
    assert not entity.is_on


@pytest.mark.parametrize("unload", [False, True])
async def test_pending_optimism_rolls_back_on_cancel_or_unload(hass, unload):
    entity = make_switch(hass)
    started = asyncio.Event()

    async def slow(call):
        started.set()
        await asyncio.Event().wait()

    hass.services.async_register("test", "slow", slow)
    task = asyncio.create_task(entity.async_turn_on())
    await asyncio.wait_for(started.wait(), 1)
    assert entity.is_on
    if unload:
        await entity.async_will_remove_from_hass()
    else:
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not entity.is_on


async def test_identical_echo_does_not_write(hass):
    entity = make_switch(hass)
    entity._apply_templates()
    entity._schedule_state_update.reset_mock()
    entity._apply_templates()
    entity._schedule_state_update.assert_not_called()


async def test_slider_burst_dispatches_final_value(hass):
    entity = make_light(hass, ["light.slow"])
    calls = []

    async def capture(call):
        calls.append(call.data["brightness"])
        hass.states.async_set("light.slow", "on", {"brightness": call.data["brightness"]})

    hass.services.async_register("light", "turn_on", capture)
    tasks = []
    for brightness in range(1, 21):
        tasks.append(asyncio.create_task(entity.async_turn_on(brightness=brightness)))
        await asyncio.sleep(0)
    await asyncio.gather(*tasks)
    await asyncio.gather(*list(entity._source_command_tasks.values()))
    assert calls == [20]
    entity._cancel_group_refresh()
