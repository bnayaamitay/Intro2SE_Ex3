"""Simulated cabin sensors: position, speed, load cell, door obstruction, vibration.

Readings are what a real controller would see (noisy) and feed the GUI telemetry and
the contract's optional ``persons`` / ``load_kg`` fields.  Door-obstruction events
change the physics (they delay closing), so predictions become estimates.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .config import SensorConfig


@dataclass(frozen=True)
class SensorReading:
    time: float
    position_floors: float
    floor_estimate: int
    speed: float               # floors / s
    load_kg: float
    load_ratio: float
    door: str
    door_obstructed: bool
    vibration_rms: float
    alarms: tuple[str, ...]


class SensorSuite:
    def __init__(self, cfg: SensorConfig, rated_load_kg: float, vmax: float, rng: random.Random):
        self.cfg = cfg
        self.rated_load_kg = rated_load_kg
        self.vmax = vmax
        self.rng = rng
        self.last_obstruction = False

    def door_obstructed(self) -> bool:
        """Sample whether the next door-closing cycle is obstructed."""
        p = self.cfg.door_obstruction_probability
        self.last_obstruction = p > 0 and self.rng.random() < p
        return self.last_obstruction

    def read(self, time: float, x: float, v: float, load_kg: float, door: str) -> SensorReading:
        c = self.cfg
        pos = x + (self.rng.gauss(0.0, c.position_noise_floors) if c.position_noise_floors else 0.0)
        spd = abs(v) + (self.rng.gauss(0.0, c.speed_noise) if c.speed_noise else 0.0)
        vib = 0.02 + 0.2 * abs(v) / self.vmax + abs(self.rng.gauss(0.0, 0.01))
        ratio = load_kg / self.rated_load_kg
        alarms = []
        if ratio > 1.0:
            alarms.append("OVERLOAD")
        if vib > c.vibration_alarm_rms:
            alarms.append("VIBRATION")
        if self.last_obstruction and door in ("closing", "opening"):
            alarms.append("DOOR_OBSTRUCTED")
        return SensorReading(time, pos, int(round(pos)), max(0.0, spd), load_kg, ratio, door,
                             self.last_obstruction, vib, tuple(alarms))
