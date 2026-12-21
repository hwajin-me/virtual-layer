"""Room-sensor setpoint compensation for air conditioners and heat pumps."""

from unittest.mock import Mock

import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from custom_components.virtual_layer import setpoint_compensation as sc
from custom_components.virtual_layer.climate import (
    CLIMATE_SCHEMA,
    VirtualClimate,
    validate_domain_options,
)
from custom_components.virtual_layer.config_flow import (
    _build_entity_config,
    _entity_form_defaults,
)

OPTS = sc.options({sc.ENABLED: True})


def test_bias_feed_forward_corrects_a_warm_unit_thermometer():
    comp = sc.SetpointCompensator()
    # Unit reads 26 near the ceiling while the room is 24: ask for target + 2.
    offset, status = comp.update(0, 24, 24, 26, "cool", OPTS)
    assert status == "compensating" and offset == pytest.approx(2.0)
    assert sc.quantize(24 + offset, 16, 30, 0.5) == 26


def test_integral_removes_lasting_error_with_one_sign_for_heat_and_cool():
    for mode in ("cool", "heat"):
        comp = sc.SetpointCompensator()
        comp.update(0, 24, 25, None, mode, OPTS)
        for minute in range(1, 61):
            offset, _ = comp.update(minute * 60, 24, 25, None, mode, OPTS)
        # Room 1 °C too warm for an hour lowers the setpoint by ~gain °C.
        assert offset == pytest.approx(-0.5, abs=0.01)
        comp = sc.SetpointCompensator()
        for minute in range(0, 61):
            offset, _ = comp.update(minute * 60, 24, 23, None, mode, OPTS)
        assert offset == pytest.approx(0.5, abs=0.01)


def test_deadband_antiwindup_and_resets():
    comp = sc.SetpointCompensator()
    for minute in range(0, 600):
        offset, _ = comp.update(minute * 60, 20, 30, 20, "cool", OPTS)
    assert offset == -OPTS["compensation_max_offset"]  # saturated, not wound up
    assert comp.integral <= comp.bias + OPTS["compensation_max_offset"] + 1e-9
    comp.update(600 * 60, 25, 25, 25, "cool", OPTS)  # target moved >= 1 °C
    assert comp.integral == 0
    comp.update(601 * 60, 25, 25.2, 25, "cool", OPTS)
    assert comp.integral == 0  # within the deadband
    comp.integral = 1.0
    comp.update(602 * 60, 25, 25, 25, "heat", OPTS)  # cool -> heat
    assert comp.integral == 0
    comp.integral, comp.bias = 1.0, 1.0
    comp.update(602 * 60 + sc.GAP_RESET + 1, 25, 25, None, "heat", OPTS)
    assert comp.integral == 0 and comp.bias is None


@pytest.mark.parametrize("mode", ["off", "fan_only", "unknown"])
def test_inactive_modes_pause(mode):
    assert sc.SetpointCompensator().update(0, 24, 25, 26, mode, OPTS) == (None, "paused")


@pytest.mark.parametrize("bad", [None, "nan", float("inf"), True])
def test_hostile_readings(bad):
    comp = sc.SetpointCompensator()
    assert comp.update(0, 24, bad, 26, "cool", OPTS)[1] == "missing_input"
    offset, _ = comp.update(0, 24, 24, bad, "cool", OPTS)
    assert offset == 0  # no unit reading: integral only


def test_rate_limit_and_external_setpoint_adoption():
    comp = sc.SetpointCompensator()
    assert comp.should_write(0, 26, 24, 0.5, OPTS)
    comp.last_write, comp.last_setpoint, comp.target = 0, 26, 24
    assert not comp.should_write(60, 25, 26, 0.5, OPTS)  # rate limited
    assert comp.should_write(60, 25, 26, 0.5, OPTS, forced=True)
    assert not comp.should_write(600, 26, 26, 0.5, OPTS)  # already there
    assert comp.external_target(26, 0.5, 600) is None
    # Someone set 23 on the remote: the room target becomes 23 - 2 = 21.
    assert comp.external_target(23, 0.5, 600) == 21
    assert comp.external_target(23, 0.5, 30) is None  # our own write settling


def test_options_are_bounded_and_restore_is_safe():
    opts = sc.options({"compensation_max_offset": 99, "compensation_deadband": "x"})
    assert opts["compensation_max_offset"] == 6
    assert opts["compensation_deadband"] == sc.DEFAULTS["compensation_deadband"]
    comp = sc.SetpointCompensator()
    comp.restore({"bias": "nan", "integral": None, "mode": 3, "last_write": 5})
    assert comp.bias is None and comp.integral == 0 and comp.mode is None
    assert comp.last_write == 5


def _config(**extra):
    return CLIMATE_SCHEMA({
        "name": "Aircon", "entity_id": "climate.virtual_aircon",
        "initial_value": "cool", "hvac_modes": ["off", "cool", "heat"],
        "source_entities": ["climate.aircon"],
        "boiler_room_temperature_entity_id": ["sensor.room"],
        sc.ENABLED: True, **extra,
    })


def _aircon(hass, state="cool", **attrs):
    hass.states.async_set("climate.aircon", state, {
        "current_temperature": 26, "temperature": 24, "min_temp": 16,
        "max_temp": 30, "target_temp_step": 0.5, **attrs,
    })


def _entity(hass, **extra):
    _aircon(hass)
    hass.states.async_set("sensor.room", "24", {"unit_of_measurement": "°C"})
    result = VirtualClimate(_config(**extra), False)
    result.hass = hass
    result.entity_id = "climate.virtual_aircon"
    result._create_state(result._config)
    result.async_write_ha_state = Mock()
    result._schedule_state_update = Mock()
    return result


async def test_user_target_writes_corrected_setpoint(hass):
    calls = []

    async def capture(call):
        calls.append(dict(call.data))

    hass.services.async_register("climate", "set_temperature", capture)
    climate = _entity(hass)
    await climate.async_set_temperature(temperature=24)
    await hass.async_block_till_done()
    assert calls == [{"entity_id": "climate.aircon", "temperature": 26.0}]
    assert climate.target_temperature == 24  # the virtual target stays the room target
    assert climate.state_attributes["compensation_status"] == "adjusted"
    assert climate.state_attributes["compensation_offset"] == 2.0


async def test_periodic_tick_holds_and_adopts_remote_changes(hass):
    from homeassistant.util import dt as dt_util

    calls = []

    async def capture(call):
        calls.append(dict(call.data))
        _aircon(hass, temperature=call.data["temperature"])

    hass.services.async_register("climate", "set_temperature", capture)
    climate = _entity(hass)
    await climate.async_set_temperature(temperature=24)
    now = dt_util.utcnow().timestamp()
    await climate._async_compensation_update(now + 60)
    assert climate.state_attributes["compensation_status"] == "holding"
    _aircon(hass, temperature=22)  # changed on the unit's remote
    await climate._async_compensation_update(now + 300)
    assert climate.target_temperature == 20  # 22 requested minus the 2 °C bias
    assert len(calls) == 1


async def test_unavailable_unit_rejects_user_command(hass):
    climate = _entity(hass)
    _aircon(hass, state="unavailable")
    with pytest.raises(HomeAssistantError):
        await climate.async_set_temperature(temperature=22)


def test_validation_and_form_round_trip():
    with pytest.raises(vol.Invalid):
        validate_domain_options({sc.ENABLED: True, "source_entities": ["climate.a"]})
    with pytest.raises(vol.Invalid):
        validate_domain_options({
            sc.ENABLED: True, "boiler_dynamic_control": True,
            "source_entities": ["climate.a"],
            "boiler_room_temperature_entity_id": ["sensor.room"],
        })
    defaults = _entity_form_defaults("Aircon", {
        "platform": "climate", sc.ENABLED: True, "compensation_max_offset": 2.5,
    })
    assert defaults[sc.ENABLED] is True
    assert defaults["compensation_max_offset"] == 2.5
    assert defaults["compensation_deadband"] == sc.DEFAULTS["compensation_deadband"]


def test_build_rejects_out_of_range_options():
    from custom_components.virtual_layer.config_flow import InvalidDomainOptions

    base = {
        "device_name": "Aircon", "entity_name": "Aircon", "platform": "climate",
        "entity_id": "climate.aircon_virtual", "initial_value": "cool",
        "initial_availability": True, "persistent": True, sc.ENABLED: True,
        "source_entities_text": "climate.aircon",
        "boiler_room_temperature_entity_id": ["sensor.room"],
    }
    _device, entity = _build_entity_config({**base, "compensation_max_offset": 2.5})
    assert entity[sc.ENABLED] is True and entity["compensation_max_offset"] == 2.5
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config({**base, "compensation_max_offset": 50})
