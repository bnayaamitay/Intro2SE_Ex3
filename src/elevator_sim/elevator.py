"""Elevator car: an event-driven state machine that executes an ordered stop plan.

    IDLE --plan--> MOVING --arrive--> DOOR_OPENING --> DWELL --> DOOR_CLOSING
      ^                                                              |
      +------------------------- plan empty -------------------------+
                                  (else MOVING to next stop)

The timing rules here are exactly the ones assumed by ``dispatch.planner.evaluate``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Protocol

from .config import SimulationConfig
from .kinematics import MotionProfile
from .model import (DOOR_PHASES, Assignment, CarPhase, CarSnapshot, Passenger,
                    PassengerState, Stop, apply_insertion)
from .sensors import SensorReading, SensorSuite

INF = math.inf


@dataclass
class StopRecord:
    """One executed stop (becomes a STOP line in the allocation output)."""
    car_id: int
    floor: int
    arrival_time: float
    boarded: list[int] = field(default_factory=list)
    alighted: list[int] = field(default_factory=list)


class CarHooks(Protocol):
    def on_stop(self, record: StopRecord) -> None: ...
    def on_board(self, p: Passenger, car: "Elevator", t: float) -> None: ...
    def on_alight(self, p: Passenger, car: "Elevator", t: float) -> None: ...
    def on_idle(self, car: "Elevator", t: float) -> None: ...
    def passenger(self, pid: int) -> Passenger: ...


class Elevator:
    def __init__(self, car_id: int, cfg: SimulationConfig, initial_floor: int,
                 rng: random.Random | None = None, park_delay: float | None = None):
        e = cfg.elevators
        self.park_delay = park_delay  # None -> parking disabled
        self.car_id = car_id
        self.h = cfg.building.floor_height_m
        self.vmax, self.accel = e.max_speed_mps, e.acceleration_mps2
        self.t_open, self.t_close = e.door_open_time_s, e.door_close_time_s
        self.t_board, self.t_alight = e.boarding_time_s, e.alighting_time_s
        self.min_dwell = e.min_dwell_time_s
        self.capacity = e.capacity_persons
        self.obstruction_delay = cfg.sensors.door_obstruction_delay_s
        self.sensors = SensorSuite(cfg.sensors, e.rated_load_kg, self.h, self.vmax,
                                   rng or random.Random(car_id))
        self.phase = CarPhase.IDLE
        self.floor = initial_floor
        self.plan: list[Stop] = []
        self.park_target: int | None = None
        self.onboard: dict[int, Passenger] = {}
        self.phase_start = 0.0
        self.phase_end = INF
        self.profile: MotionProfile | None = None
        self.profile_start = 0.0
        self.park_check_at: float | None = None
        self.odometer_m = 0.0
        self.stops_made = 0
        self._current_stop: StopRecord | None = None

    # ----------------------------------------------------------- queries
    def position(self, t: float) -> tuple[float, float]:
        if self.phase == CarPhase.MOVING and self.profile is not None:
            return self.profile.state_at(t - self.profile_start)
        return self.floor * self.h, 0.0

    def display_floor(self, t: float) -> float:
        return self.position(t)[0] / self.h

    def next_event_time(self) -> float:
        if self.phase == CarPhase.IDLE:
            return self.park_check_at if self.park_check_at is not None else INF
        return self.phase_end

    @property
    def load(self) -> int:
        return len(self.onboard)

    @property
    def load_kg(self) -> float:
        return sum(p.weight_kg for p in self.onboard.values())

    @property
    def door_state(self) -> str:
        return {CarPhase.DOOR_OPENING: "opening", CarPhase.DWELL: "open",
                CarPhase.DOOR_CLOSING: "closing"}.get(self.phase, "closed")

    def snapshot(self, now: float) -> CarSnapshot:
        x, v = self.position(now)
        floor = self.floor if self.phase != CarPhase.MOVING else int(round(x / self.h))
        return CarSnapshot(self.car_id, self.phase, floor, x, v, self.phase_start,
                           self.phase_end, tuple(self.onboard), tuple(s.copy() for s in self.plan))

    def read_sensors(self, now: float) -> SensorReading:
        x, v = self.position(now)
        return self.sensors.read(now, x, v, self.load_kg, self.door_state)

    # ------------------------------------------------------ plan changes
    def apply_assignment(self, a: Assignment, p: Passenger, now: float,
                         hooks: CarHooks) -> None:
        if a.car_id != self.car_id:
            raise ValueError("assignment for another car")
        self.plan = apply_insertion(self.plan, p.pid, p.src, p.target, a.spec)
        self.park_target = None
        self.park_check_at = None
        self._on_plan_changed(now, hooks)

    def park(self, floor: int, now: float) -> None:
        """Send an idle car to wait at ``floor`` (pre-empted by any assignment)."""
        if self.plan or self.phase != CarPhase.IDLE:
            return
        self.park_check_at = None
        if floor == self.floor:
            return
        self.park_target = floor
        self._start_motion(now, floor)

    def _on_plan_changed(self, now: float, hooks: CarHooks) -> None:
        ph = self.phase
        if ph == CarPhase.IDLE:
            if self.plan:
                self._depart_or_open(now)
        elif ph == CarPhase.MOVING:
            target = self.plan[0].floor if self.plan else self.park_target
            if target is not None and (self.profile is None or target * self.h != self.profile.target):
                self._start_motion(now, target)
        elif ph == CarPhase.DWELL:
            s0 = self.plan[0]
            nb = len(s0.pickups)
            na = len(s0.dropoffs)
            if nb or na:
                self._exchange(s0, now, hooks)
                self.phase_end += na * self.t_alight + nb * self.t_board
        elif ph == CarPhase.DOOR_CLOSING:
            s0 = self.plan[0]
            if s0.pickups or s0.dropoffs:
                frac = min(1.0, (now - self.phase_start) / self.t_close) if self.t_close > 0 else 1.0
                self._set_phase(CarPhase.DOOR_OPENING, now, now + frac * self.t_open)
        # DOOR_OPENING: new pickups are processed when the doors finish opening

    # ------------------------------------------------------------ events
    def on_event(self, now: float, hooks: CarHooks) -> None:
        ph = self.phase
        if ph == CarPhase.IDLE:
            self.park_check_at = None
            hooks.on_idle(self, now)
        elif ph == CarPhase.MOVING:
            self._finish_motion(now)
            if self.plan and self.plan[0].floor == self.floor:
                self._open_doors(now)
            else:  # reached a parking spot
                self.park_target = None
                self._set_phase(CarPhase.IDLE, now, INF)
        elif ph == CarPhase.DOOR_OPENING:
            s0 = self.plan[0]
            na, nb = len(s0.dropoffs), len(s0.pickups)
            self._exchange(s0, now, hooks)
            dwell = max(self.min_dwell, na * self.t_alight + nb * self.t_board)
            self._set_phase(CarPhase.DWELL, now, now + dwell)
        elif ph == CarPhase.DWELL:
            extra = self.obstruction_delay if self.sensors.door_obstructed() else 0.0
            self._set_phase(CarPhase.DOOR_CLOSING, now, now + self.t_close + extra)
        elif ph == CarPhase.DOOR_CLOSING:
            self.plan.pop(0)
            if self._current_stop is not None:
                hooks.on_stop(self._current_stop)
                self._current_stop = None
            if self.plan:
                self._depart_or_open(now)
            else:
                self._set_phase(CarPhase.IDLE, now, INF)
                if self.park_delay is not None:
                    self.park_check_at = now + self.park_delay

    # ----------------------------------------------------------- helpers
    def _set_phase(self, phase: CarPhase, start: float, end: float) -> None:
        self.phase, self.phase_start, self.phase_end = phase, start, end

    def _depart_or_open(self, now: float) -> None:
        if self.plan[0].floor == self.floor:
            self._open_doors(now)
        else:
            self._start_motion(now, self.plan[0].floor)

    def _open_doors(self, now: float) -> None:
        self.stops_made += 1
        self._current_stop = StopRecord(self.car_id, self.floor, now)
        self._set_phase(CarPhase.DOOR_OPENING, now, now + self.t_open)

    def _start_motion(self, now: float, floor: int) -> None:
        x, v = self.position(now)
        if self.phase == CarPhase.MOVING and self.profile is not None:
            self.odometer_m += self.profile.distance_until(now - self.profile_start)
        self.profile = MotionProfile(x, v, floor * self.h, self.vmax, self.accel)
        self.profile_start = now
        self._set_phase(CarPhase.MOVING, now, now + self.profile.duration)

    def _finish_motion(self, now: float) -> None:
        assert self.profile is not None
        self.odometer_m += self.profile.distance_until(self.profile.duration)
        self.floor = int(round(self.profile.target / self.h))
        self.profile = None

    def _exchange(self, stop: Stop, now: float, hooks: CarHooks) -> None:
        """Alight then board the passengers listed on ``stop`` (lists are consumed)."""
        rec = self._current_stop
        for pid in stop.dropoffs:
            p = self.onboard.pop(pid)
            p.state, p.arrival_time = PassengerState.DELIVERED, now
            if rec is not None:
                rec.alighted.append(pid)
            hooks.on_alight(p, self, now)
        for pid in stop.pickups:
            p = hooks.passenger(pid)
            if len(self.onboard) >= self.capacity:
                raise RuntimeError(f"car {self.car_id} over capacity boarding {pid}")
            p.state, p.board_time = PassengerState.RIDING, now
            self.onboard[pid] = p
            if rec is not None:
                rec.boarded.append(pid)
            hooks.on_board(p, self, now)
        stop.dropoffs.clear()
        stop.pickups.clear()

    @property
    def in_door_phase(self) -> bool:
        return self.phase in DOOR_PHASES
