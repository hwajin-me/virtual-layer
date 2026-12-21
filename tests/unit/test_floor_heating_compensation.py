"""Regression coverage for quantized room feedback and floor control."""
from custom_components.virtual_layer import boiler_control as bc
import pytest


def test_quantized_trend_needs_five_minutes():
    history = bc.ThermalHistory()
    history.observe(0, 20, 40, True)
    assert history.observe(60, 20.1, 40, True)["room_temperature_rate"] == 0


def test_idle_does_not_accumulate():
    history = bc.ThermalHistory()
    history.observe(0, 20, 40, False)
    assert history.observe(60, 20, 40, False)["heat_accumulation"] == 0


def test_least_squares_and_deadband():
    history = bc.ThermalHistory()
    for minute in range(11):
        values = history.observe(minute * 60, 20 + minute * 0.1, 40, True)
    assert values["room_temperature_rate"] == pytest.approx(0.1)
    history = bc.ThermalHistory()
    for minute in range(11):
        values = history.observe(minute * 60, 20 + (minute % 2) * 0.1, 40, True)
    assert values["room_temperature_rate"] == 0


@pytest.mark.parametrize("mode,weights,expected", [
    ("average", {}, 21), ("coldest", {}, 20),
    ("weighted", {"a": 25, "b": 75}, 21.5), ("weighted", {}, None),
])
def test_room_aggregation(mode, weights, expected):
    assert bc.aggregate_rooms([("a", 20), ("b", 22), ("bad", None)], mode, weights) == expected


def test_projection_and_minimum_cycle_times():
    floor = bc.FloorControl()
    opts = bc.FLOOR_DEFAULTS
    projected, effective = floor.observe(0, 20, 22, 0.01, opts)
    # The slab's further rise is the area under a rate decaying over the lag.
    assert projected == pytest.approx(20.45)
    assert effective == 22
    assert floor.active
    floor.observe(60, 22, 22, 0, opts)
    assert floor.active
    floor.observe(600, 22, 22, 0, opts)
    assert not floor.active
    floor.observe(660, 20, 22, 0, opts)
    assert not floor.active
    floor.observe(1200, 20, 22, 0, opts)
    assert floor.active


def test_overshoot_learning_restore_and_reset():
    floor = bc.FloorControl()
    floor.observe(0, 20, 22, 0, bc.FLOOR_DEFAULTS)
    floor.observe(600, 22, 22, 0, bc.FLOOR_DEFAULTS)
    floor.observe(1200, 23, 22, 0, bc.FLOOR_DEFAULTS)
    floor.observe(1800, 20, 22, 0, bc.FLOOR_DEFAULTS)
    assert floor.offset == pytest.approx(0.1)
    restored = bc.FloorControl()
    restored.restore(floor.as_dict())
    assert restored.as_dict() == floor.as_dict()
    restored.observe(1860, 20, 24, 0, bc.FLOOR_DEFAULTS)
    assert restored.offset == 0


def test_defaults_are_opt_in():
    assert bc.FLOOR_DEFAULTS["floor_compensation_enabled"] is False


def test_projection_is_capped_and_smoothed():
    floor = bc.FloorControl()
    opts = bc.FLOOR_DEFAULTS
    projected, _ = floor.observe(0, 20, 22, 0.5, opts)  # implausible trend
    assert projected == pytest.approx(20 + bc.MAX_PROJECTED_RISE)
    floor = bc.FloorControl()
    floor.observe(0, 20, 22, 0.02, opts)
    projected, _ = floor.observe(60, 20, 22, 0.0, opts)  # one noisy zero sample
    assert projected == pytest.approx(20 + 0.014 * 45)


def test_undershoot_learning_lets_the_next_cycle_run_longer():
    floor = bc.FloorControl()
    opts = bc.FLOOR_DEFAULTS
    floor.observe(0, 20, 22, 0, opts)
    floor.observe(600, 21.6, 22, 0.05, opts)  # projection stops the cycle early
    assert not floor.active
    for now in range(1200, 1800, 60):  # room peaked at 21.6, then cooled
        floor.observe(now, 21.4, 22, 0, opts)
        if floor.active:
            break
    assert floor.active
    assert floor.offset == pytest.approx(-0.04)
    assert floor.observe(now + 60, 21.4, 22, 0, opts)[1] > 22


def test_restore_without_cycle_stop_cannot_crash():
    floor = bc.FloorControl()
    floor.restore({"peak": 23, "cycle_stop": None, "timestamp": 0, "target": 22,
                   "offset": 99, "rate": "nan"})
    assert floor.peak is None and floor.offset == 2 and floor.rate == 0
    floor.observe(60, 21, 22, 0, bc.FLOOR_DEFAULTS)
