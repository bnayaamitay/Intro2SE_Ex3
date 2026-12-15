"""Elevator car: an event-driven state machine that executes an ordered stop plan.

    IDLE --plan--> MOVING --arrive--> DOOR_OPENING --> DWELL --> DOOR_CLOSING
      ^                                                              |
      +------------------------- plan empty -------------------------+
                                  (else MOVING to next stop)

Positions are in floors.  Each car has its own contract parameters (speed,
acceleration, doors, capacity, served floors).  Dwell = the sum of the *actual*
boarding/alighting times of the people at the stop (contract: one random time per
person, used for both entering and leaving).  The planner predicts with the mean.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Protocol

from .config import SimulationConfig
from .contract import ElevatorState
from .kinematics import EPS, MotionProfile
from .model import DOOR_PHASES, CarPhase, CarSnapshot, InsertionSpec, Passenger, PassengerState, Stop, apply_insertion
from .sensors import SensorReading, SensorSuite

INF = math.inf


@dataclass
class StopRecord:
    """One executed stop."""
    car_id: int
    floor: int
    arrival_time: float
    open_time: float | None = None   # doors fully open (contract STOP time)
    boarded: list[int] = field(default_factory=list)
    alighted: list[int] = field(default_factory=list)
    # (time, boarded, alighted) per door-open exchange; later entries are late boarders
    exchanges: list[tuple[float, list[int], list[int]]] = field(default_factory=list)


class CarHooks(Protocol):
    def on_stop(self, record: StopRecord) -> None: ...
    def on_board(self, p: Passenger, car: "Elevator", t: float) -> None: ...
    def on_alight(self, p: Passenger, car: "Elevator", t: float) -> None: ...
    def on_left_behind(self, p: Passenger, car: "Elevator", t: float) -> None: ...
    def on_idle(self, car: "Elevator", t: float) -> None: ...
    def passenger(self, pid: int) -> Passenger: ...


class Elevator:
    def __init__(self, car_id: int, cfg: SimulationConfig, rng: random.Random | None = None,
                 park_delay: float | None = None, enforce_weight: bool = True):
        spec = cfg.elevators[car_id]
        self.car_id = car_id
        self.spec = spec
        self.name = spec.id
        self.vmax, self.accel = spec.max_speed, spec.acceleration
        self.t_open, self.t_close = spec.door_open_s, spec.door_close_s
        self.capacity = cfg.capacity(spec)
        self.max_weight = spec.max_weight_kg if enforce_weight else INF
        self.served = frozenset(spec.floors)
        self.park_delay = park_delay  # None -> parking disabled
        self.obstruction_delay = cfg.sensors.door_obstruction_delay_s
        self.sensors = SensorSuite(cfg.sensors, spec.max_weight_kg, self.vmax, rng or random.Random(car_id))
        self.phase = CarPhase.IDLE
        self.floor = spec.initial_floor
        self.plan: list[Stop] = []
        self.park_target: int | None = None
        self.onboard: dict[int, Passenger] = {}
        self.phase_start = 0.0
        self.phase_end = INF
        self.profile: MotionProfile | None = None
        self.profile_start = 0.0
        self.park_check_at: float | None = None
        self.odometer = 0.0
        self.stops_made = 0
        self._current_stop: StopRecord | None = None

    # ----------------------------------------------------------- queries
    def position(self, t: float) -> tuple[float, float]:
        if self.phase == CarPhase.MOVING and self.profile is not None:
            return self.profile.state_at(t - self.profile_start)
        return float(self.floor), 0.0

    def display_floor(self, t: float) -> float:
        return self.position(t)[0]

    def last_floor(self, t: float) -> int:
        """Contract ``floor``: current floor, or the last floor passed while moving."""
        if self.phase != CarPhase.MOVING:
            return self.floor
        x, v = self.position(t)
        return math.floor(x + EPS) if v >= 0 else math.ceil(x - EPS)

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

    @property
    def in_door_phase(self) -> bool:
        return self.phase in DOOR_PHASES

    def snapshot(self, now: float) -> CarSnapshot:
        x, v = self.position(now)
        floor = self.floor if self.phase != CarPhase.MOVING else int(round(x))
        return CarSnapshot(self.car_id, self.phase, floor, x, v, self.phase_start,
                           self.phase_end, tuple(self.onboard), tuple(s.copy() for s in self.plan))

    def state(self, now: float) -> ElevatorState:
        """Contract ``ElevatorState`` report."""
        return ElevatorState(self.name, now, self.last_floor(now), tuple(s.floor for s in self.plan),
                             self.load, round(self.load_kg, 1))

    def read_sensors(self, now: float) -> SensorReading:
        x, v = self.position(now)
        return self.sensors.read(now, x, v, self.load_kg, self.door_state)

    # ------------------------------------------------------ plan changes
    def insert(self, p: Passenger, spec: InsertionSpec, now: float, hooks: CarHooks) -> None:
        self.plan = apply_insertion(self.plan, p.pid, p.src, p.target, spec)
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
            if target is not None and (self.profile is None or target != self.profile.target):
                self._start_motion(now, target)
        elif ph == CarPhase.DWELL:
            s0 = self.plan[0]
            if s0.pickups or s0.dropoffs:
                self.phase_end += self._exchange(s0, now, hooks)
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
            if self._current_stop is not None and self._current_stop.open_time is None:
                self._current_stop.open_time = now
            dwell = self._exchange(self.plan[0], now, hooks)
            self._set_phase(CarPhase.DWELL, now, now + dwell)
        elif ph == CarPhase.DWELL:
            obstructed = self.sensors.door_obstructed()
            extra = self.obstruction_delay if obstructed else 0.0
            self._set_phase(CarPhase.DOOR_CLOSING, now, now + self.t_close + extra)
            self.sensors.sample_alarms(now, float(self.floor), 0.0, self.load_kg, "closing")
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
            self.odometer += self.profile.distance_until(now - self.profile_start)
        self.profile = MotionProfile(x, v, float(floor), self.vmax, self.accel)
        self.profile_start = now
        self._set_phase(CarPhase.MOVING, now, now + self.profile.duration)
        mid_x, mid_v = self.profile.state_at(self.profile.duration / 2)   # cruise: vibration check
        self.sensors.sample_alarms(now + self.profile.duration / 2, mid_x, mid_v, self.load_kg, "closed")

    def _finish_motion(self, now: float) -> None:
        assert self.profile is not None
        self.odometer += self.profile.distance_until(self.profile.duration)
        self.floor = int(round(self.profile.target))
        self.profile = None

    def _exchange(self, stop: Stop, now: float, hooks: CarHooks) -> float:
        """Alight then board the people listed on ``stop``; return the time it takes."""
        rec = self._current_stop
        if rec is not None and not rec.exchanges:
            rec.exchanges.append((now, [], []))
        elif rec is not None and now > rec.exchanges[-1][0] + EPS and (stop.pickups or stop.dropoffs):
            rec.exchanges.append((now, [], []))   # late boarders get their own STOP row
        busy = 0.0
        for pid in stop.dropoffs:
            p = self.onboard.pop(pid)
            p.state, p.arrival_time = PassengerState.DELIVERED, now
            busy += p.board_s
            if rec is not None:
                rec.alighted.append(pid)
                rec.exchanges[-1][2].append(pid)
            hooks.on_alight(p, self, now)
        for pid in stop.pickups:
            p = hooks.passenger(pid)
            if len(self.onboard) >= self.capacity or self.load_kg + p.weight_kg > self.max_weight:
                self._drop_from_plan(pid)
                hooks.on_left_behind(p, self, now)
                continue
            p.state, p.board_time = PassengerState.RIDING, now
            busy += p.board_s
            self.onboard[pid] = p
            if rec is not None:
                rec.boarded.append(pid)
                rec.exchanges[-1][1].append(pid)
            hooks.on_board(p, self, now)
        stop.dropoffs.clear()
        stop.pickups.clear()
        return busy

    def _drop_from_plan(self, pid: int) -> None:
        """Forget a passenger who could not board (contract: they will call again)."""
        for s in self.plan[1:]:
            if pid in s.dropoffs:
                s.dropoffs.remove(pid)
        self.plan = [self.plan[0]] + [s for s in self.plan[1:] if s.pickups or s.dropoffs]
