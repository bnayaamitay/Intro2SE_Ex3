"""Simulated cabin sensors: position, speed, load cell, door obstruction, vibration.

The readings are what a real controller would see (noisy), and are exposed as
telemetry to the GUI / logs.  Door-obstruction events are the one sensor effect
that changes the physics: they delay door closing, so the dispatcher's
predictions become estimates rather than exact values (as in a real building).
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .config import SensorConfig


@dataclass(frozen=True)
class SensorReading:
    time: float
    position_m: float
    floor_estimate: int
    speed_mps: float
    load_kg: float
    load_ratio: float
    door: str
    door_obstructed: bool
    vibration_rms: float
    alarms: tuple[str, ...]


class SensorSuite:
    def __init__(self, cfg: SensorConfig, rated_load_kg: float, floor_height: float,
                 vmax: float, rng: random.Random):
        self.cfg = cfg
        self.rated_load_kg = rated_load_kg
        self.floor_height = floor_height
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
        pos = x + self.rng.gauss(0.0, c.position_noise_m) if c.position_noise_m else x
        spd = abs(v) + (self.rng.gauss(0.0, c.speed_noise_mps) if c.speed_noise_mps else 0.0)
        vib = 0.02 + 0.2 * abs(v) / self.vmax + abs(self.rng.gauss(0.0, 0.01))
        ratio = load_kg / self.rated_load_kg
        alarms = []
        if ratio > 1.0:
            alarms.append("OVERLOAD")
        if vib > c.vibration_alarm_rms:
            alarms.append("VIBRATION")
        if self.last_obstruction and door in ("closing", "opening"):
            alarms.append("DOOR_OBSTRUCTED")
        return SensorReading(time, pos, int(round(pos / self.floor_height)), max(0.0, spd),
                             load_kg, ratio, door, self.last_obstruction, vib, tuple(alarms))
