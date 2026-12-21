"""Opt-in room-feedback control for one boiler; all temperatures are Celsius."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

ENABLED = "boiler_dynamic_control"
FORMULA = "boiler_dynamic_template"
CALIBRATION_ENABLED = "boiler_temperature_calibration_enabled"
DEFAULT_FORMULA = (
    "{{ base_water_temperature + "
    "([8, [0, (temperature - room_temperature) * 1.5] | max] | min) "
    "- ([8, [0, room_temperature_rate * 20] | max] | min) "
    "- ([5, heat_accumulation / 120] | min) }}"
)
INTERVAL = 60
MIN_COMMAND_INTERVAL = 120
# After heating stops, a slab keeps warming the room at a rate that decays to
# zero over roughly ``slab_lag_minutes``; the expected further rise is the area
# under that decaying rate (rate * lag / 2).  Bounded so one noisy trend
# estimate from 0.1 °C-quantized sensors cannot end a cycle by itself.
MAX_PROJECTED_RISE = 1.5
RATE_SMOOTHING = 0.3
OFFSET_LIMITS = (-1.0, 2.0)

# Defaults are deliberately inert until floor compensation is enabled.
FLOOR_DEFAULTS = {
    "floor_compensation_enabled": False, "slab_lag_minutes": 90,
    "stop_margin": 0.2, "min_on_minutes": 10, "min_off_minutes": 10,
    "restart_band": 0.3, "cycle_mode_writes": False,
    "outdoor_temperature_entity_id": "", "water_at_0c": 40,
    "weather_slope": 0.5, "water_ramp_c_per_min": 0.5,
    "room_aggregation": "average", "room_weights": {},
}
FLOOR_BOUNDS = {
    "slab_lag_minutes": (0, 180), "stop_margin": (0, 1),
    "min_on_minutes": (0, 60), "min_off_minutes": (0, 60),
    "restart_band": (0.1, 2), "water_at_0c": (20, 70),
    "weather_slope": (0, 2), "water_ramp_c_per_min": (0.1, 2),
}


def aggregate_rooms(readings, mode="average", weights=None):
    """Aggregate valid sensor pairs; zero total weight pauses control."""
    readings = [(key, finite(value)) for key, value in readings]
    readings = [(key, value) for key, value in readings if value is not None]
    if not readings:
        return None
    if mode == "coldest":
        return min(value for _, value in readings)
    if mode == "weighted":
        weighted = [(value, finite((weights or {}).get(key, 0))) for key, value in readings]
        weighted = [(v, w) for v, w in weighted if w is not None and 0 < w <= 100]
        total = sum(w for _, w in weighted)
        return sum(v * w for v, w in weighted) / total if total else None
    return sum(value / len(readings) for _, value in readings)


@dataclass
class FloorControl:
    """Restorable cycle state; no timestamps need to enter recorder attributes."""
    offset: float = 0
    timestamp: float | None = None
    target: float | None = None
    cycle_start: float | None = None
    cycle_stop: float | None = None
    peak: float | None = None
    rate: float = 0
    active: bool = False
    last_water: float | None = None
    last_write: float | None = None

    def restore(self, data):
        if not isinstance(data, Mapping):
            return
        for name in ("timestamp", "target", "cycle_start", "cycle_stop", "peak", "last_water", "last_write"):
            setattr(self, name, finite(data.get(name)))
        self.offset = max(OFFSET_LIMITS[0], min(OFFSET_LIMITS[1], finite(data.get("offset")) or 0))
        self.rate = finite(data.get("rate")) or 0
        self.active = data.get("active") is True and self.cycle_start is not None
        if self.cycle_stop is None:
            # A peak is only meaningful after a recorded stop; a damaged or
            # partial snapshot used to raise TypeError on every tick.
            self.peak = None

    def as_dict(self):
        return dict(vars(self))

    def observe(self, now, room, target, rate, options):
        if (self.timestamp is not None and now - self.timestamp > 1800
                or self.target is not None and abs(target - self.target) > 1):
            self.offset, self.peak, self.cycle_stop = 0, None, None
            self.active, self.cycle_start = False, None
        sample = finite(rate) or 0
        # Seed the smoothed trend on the first sample of a run.
        self.rate = sample if self.timestamp is None else (
            self.rate + RATE_SMOOTHING * (sample - self.rate))
        self.timestamp, self.target = now, target
        rise = max(0, self.rate) * options.get("slab_lag_minutes", 90) / 2
        projected = room + min(MAX_PROJECTED_RISE, rise)
        effective = target - self.offset
        if self.active:
            if (projected >= effective - options.get("stop_margin", 0.2)
                    and now - self.cycle_start >= options.get("min_on_minutes", 10) * 60):
                self.active, self.cycle_stop, self.peak = False, now, room
        elif (projected < effective - options.get("restart_band", 0.3)
              and (self.cycle_stop is None or now - self.cycle_stop >= options.get("min_off_minutes", 10) * 60)):
            self.active, self.cycle_start = True, now
        if self.peak is not None and self.cycle_stop is not None:
            self.peak = max(self.peak, room)
            if self.active or now - self.cycle_stop >= 10800:
                # Learn both directions: overshoot stops the next cycle
                # earlier, a peak that never reached target lets it run longer.
                self.offset = min(OFFSET_LIMITS[1], max(
                    OFFSET_LIMITS[0], 0.9 * self.offset + 0.1 * (self.peak - target)))
                self.peak = None
        return projected, effective


def finite(value):
    """Accept finite numeric values, never booleans or missing readings."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


@dataclass
class ThermalHistory:
    """Decaying temperature-time proxy, not a measurement of stored energy."""

    accumulation: float = 0
    timestamp: float | None = None
    heating_minutes: float = 0
    was_heating: bool = False
    samples: deque = field(default_factory=deque)

    def observe(self, timestamp, room, water, heating):
        elapsed = max(0, timestamp - self.timestamp) if self.timestamp is not None else 0
        decay = math.exp(-elapsed / 1800)
        self.accumulation *= decay
        continuous = self.timestamp is not None and 0 < elapsed <= 120
        observed_heating = heating and room is not None and water is not None
        if continuous and observed_heating and self.was_heating:
            self.heating_minutes += elapsed / 60
            if room is not None and water is not None:
                gain = finite(max(0, water - room) * (30 * (1 - decay)))
                if gain is not None:
                    self.accumulation = min(3000, self.accumulation + gain)
        else:
            self.heating_minutes = 0
        if not continuous or room is None:
            self.samples.clear()
        if room is not None:
            self.samples.append((timestamp, room))
        while self.samples and timestamp - self.samples[0][0] > 600:
            self.samples.popleft()
        rate = 0
        if len(self.samples) >= 2:
            duration = timestamp - self.samples[0][0]
            if duration >= 300:
                xs = [(t - timestamp) / 60 for t, _ in self.samples]
                ys = [v for _, v in self.samples]
                xmean, ymean = sum(xs) / len(xs), sum(ys) / len(ys)
                denominator = sum((x - xmean) ** 2 for x in xs)
                rate = finite(sum((x - xmean) * (y - ymean)
                                  for x, y in zip(xs, ys)) / denominator) or 0
                if abs(rate) < 0.01:
                    rate = 0
        self.timestamp = timestamp
        self.was_heating = observed_heating
        return {
            "room_temperature_rate": rate,
            "heating_elapsed_minutes": self.heating_minutes,
            "heat_accumulation": self.accumulation,
        }
