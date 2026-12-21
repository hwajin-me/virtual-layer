"""Room-sensor setpoint compensation for air conditioners and heat pumps.

An air conditioner regulates on its own thermometer, which usually sits in
the warm air near the ceiling or in the return-air path.  The room the user
cares about is measured by separate room sensors.  This controller keeps the
user's room target on the virtual climate and writes a corrected setpoint to
the real unit:

    setpoint = target + bias - integral

* ``bias`` is the smoothed difference between the unit's own reading and the
  room (feed-forward): if the unit reads 2 °C warmer than the room, it must
  be asked for target + 2 °C to make the room reach target.
* ``integral`` slowly removes the remaining steady-state error.  It has the
  same sign for cooling and heating: a room warmer than target lowers the
  setpoint, a colder room raises it.

All values are Celsius.  The controller is pure (no Home Assistant objects)
so it can be tested deterministically; climate.py supplies readings.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

ENABLED = "setpoint_compensation_enabled"
DEFAULTS = {
    ENABLED: False,
    "compensation_max_offset": 3.0,
    "compensation_deadband": 0.3,
    "compensation_integral_gain": 0.5,
    "compensation_min_interval_minutes": 5,
}
BOUNDS = {
    "compensation_max_offset": (0.5, 6),
    "compensation_deadband": (0, 2),
    "compensation_integral_gain": (0, 3),
    "compensation_min_interval_minutes": (1, 60),
}
OPTION_KEYS = tuple(DEFAULTS)
INTERVAL = 60
ACTIVE_MODES = frozenset({"cool", "heat", "heat_cool", "auto", "dry"})
BIAS_TIME_CONSTANT = 600  # seconds; unit/room difference changes slowly
GAP_RESET = 1800  # seconds without readings resets the learned state
TARGET_RESET = 1.0  # °C target change that invalidates the integral


def finite(value):
    """Return a finite float, rejecting booleans and missing values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def options(config: Mapping) -> dict:
    """Return bounded options with defaults (tolerates damaged storage)."""
    result: dict = {ENABLED: config.get(ENABLED) is True}
    for key, (low, high) in BOUNDS.items():
        value = finite(config.get(key, DEFAULTS[key]))
        result[key] = DEFAULTS[key] if value is None else max(low, min(high, value))
    return result


def quantize(value: float, minimum: float, maximum: float, step: float) -> float:
    """Clamp to the unit's range and round to its setpoint step."""
    value = max(minimum, min(maximum, value))
    if step > 0:
        value = minimum + round((value - minimum) / step) * step
        value = max(minimum, min(maximum, value))
    return round(value, 3)


@dataclass
class SetpointCompensator:
    """Restorable compensation state."""

    bias: float | None = None
    integral: float = 0.0
    timestamp: float | None = None
    target: float | None = None
    mode: str | None = None
    last_setpoint: float | None = None
    last_write: float | None = None

    def restore(self, data) -> None:
        if not isinstance(data, Mapping):
            return
        for name in ("bias", "timestamp", "target", "last_setpoint", "last_write"):
            setattr(self, name, finite(data.get(name)))
        self.integral = finite(data.get("integral")) or 0.0
        mode = data.get("mode")
        self.mode = mode if isinstance(mode, str) else None

    def as_dict(self) -> dict:
        return dict(vars(self))

    def reset(self) -> None:
        self.bias, self.integral, self.timestamp = None, 0.0, None

    def update(self, now, target, room, unit_reading, mode, opts):
        """Return ``(offset, status)``; offset is None when paused."""
        target, room = finite(target), finite(room)
        unit_reading = finite(unit_reading)
        if mode not in ACTIVE_MODES:
            self.timestamp = None
            return None, "paused"
        if target is None or room is None:
            self.timestamp = None
            return None, "missing_input"
        max_offset = opts["compensation_max_offset"]
        gap = self.timestamp is not None and (
            now < self.timestamp or now - self.timestamp > GAP_RESET
        )
        if gap:
            # Readings stopped (or the clock jumped): relearn from scratch.
            self.bias, self.integral = None, 0.0
        elapsed = 0.0 if self.timestamp is None or gap else now - self.timestamp
        if self.target is not None and abs(target - self.target) >= TARGET_RESET:
            self.integral = 0.0
        if self.mode is not None and mode != self.mode and "heat" in (
                mode, self.mode) and "cool" in (mode, self.mode):
            # Switching between heating and cooling invalidates the history.
            self.integral = 0.0
        self.target, self.mode, self.timestamp = target, mode, now

        if unit_reading is not None:
            measured = max(-max_offset, min(max_offset, unit_reading - room))
            if self.bias is None:
                self.bias = measured
            else:
                alpha = 1 - math.exp(-elapsed / BIAS_TIME_CONSTANT) if elapsed else 0.0
                self.bias += alpha * (measured - self.bias)
        bias = self.bias or 0.0

        error = room - target
        gain = opts["compensation_integral_gain"]
        if abs(error) > opts["compensation_deadband"] and gain and elapsed:
            candidate = self.integral + gain * error * elapsed / 3600
            # Anti-windup: never integrate past what the offset limit can
            # express (offset = bias - integral stays within ±max_offset).
            self.integral = max(bias - max_offset, min(bias + max_offset, candidate))
        offset = max(-max_offset, min(max_offset, bias - self.integral))
        return offset, "compensating"

    def should_write(self, now, setpoint, current_setpoint, step, opts, *, forced=False):
        """Decide whether a write is useful and allowed by the rate limit."""
        if current_setpoint is not None and abs(setpoint - current_setpoint) < max(step, 0.1) - 1e-9:
            return False
        if forced or self.last_write is None:
            return True
        return now - self.last_write >= opts["compensation_min_interval_minutes"] * 60

    def external_target(self, current_setpoint, step, now):
        """Detect a setpoint changed on the unit itself (remote, app).

        Returns the implied room target when the unit no longer holds the
        setpoint this controller wrote, otherwise None.
        """
        if (self.last_setpoint is None or current_setpoint is None
                or self.last_write is None or now - self.last_write < 90):
            return None
        if abs(current_setpoint - self.last_setpoint) < max(step, 0.5) - 1e-9:
            return None
        offset = (self.last_setpoint - self.target) if self.target is not None else 0.0
        return current_setpoint - offset
