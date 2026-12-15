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
        # readings use their own stream so telemetry never changes the physics draws
        self.noise_rng = random.Random(0x5E5)
        self.last_obstruction = False
        self.obstructions = 0
        self.alarm_counts: dict[str, int] = {}

    def door_obstructed(self) -> bool:
        """Sample whether the next door-closing cycle is obstructed."""
        p = self.cfg.door_obstruction_probability
        self.last_obstruction = p > 0 and self.rng.random() < p
        self.obstructions += self.last_obstruction
        return self.last_obstruction

    def sample_alarms(self, time: float, x: float, v: float, load_kg: float, door: str) -> None:
        """Take a reading and add its alarms to the run totals (``alarm_counts``)."""
        for name in self.read(time, x, v, load_kg, door).alarms:
            self.alarm_counts[name] = self.alarm_counts.get(name, 0) + 1

    def read(self, time: float, x: float, v: float, load_kg: float, door: str) -> SensorReading:
        c = self.cfg
        pos = x + (self.noise_rng.gauss(0.0, c.position_noise_floors) if c.position_noise_floors else 0.0)
        spd = abs(v) + (self.noise_rng.gauss(0.0, c.speed_noise) if c.speed_noise else 0.0)
        vib = 0.02 + 0.2 * abs(v) / self.vmax + abs(self.noise_rng.gauss(0.0, 0.01))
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
