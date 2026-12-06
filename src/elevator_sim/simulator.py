"""Discrete-event building simulation.

Time advances from event to event (request arrivals, car phase changes), so all
timestamps are exact and independent of any tick size.  ``advance_to(t)`` lets a
GUI run the same engine in (scaled) real time.
"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .config import SimulationConfig
from .dispatch.base import Dispatcher
from .elevator import Elevator, StopRecord
from .metrics import Metrics, compute_metrics
from .model import (Assignment, BuildingView, Passenger, PassengerState,
                    PassengerView, Request)

INF = math.inf


@dataclass
class SimEvent:
    """Notification for observers (GUI, loggers)."""
    kind: str               # request | board | alight | stop | park
    time: float
    car_id: int | None = None
    passenger: Passenger | None = None
    stop: StopRecord | None = None
    floor: int | None = None


@dataclass
class SimulationResult:
    passengers: list[Passenger]
    stops: list[StopRecord]
    metrics: Metrics
    end_time: float
    algorithm: str
    completed: bool


class Simulation:
    def __init__(self, cfg: SimulationConfig, dispatcher: Dispatcher,
                 requests: Iterable[Request] = (), seed: int | None = None):
        self.cfg = cfg
        self.dispatcher = dispatcher
        seed = cfg.traffic.seed if seed is None else seed
        self.rng = random.Random(seed + 7919)
        park_delay = cfg.dispatcher.parking.idle_delay_s if dispatcher.parking_enabled else None
        self.elevators = [Elevator(i, cfg, f, random.Random(seed * 31 + i), park_delay)
                          for i, f in enumerate(cfg.initial_floors)]
        self.now = 0.0
        self.passengers: dict[int, Passenger] = {}
        self.stops: list[StopRecord] = []
        self._pending: list[tuple[float, int, int, int, bool]] = []
        self._seq = 0
        self._next_pid = 0
        self.listeners: list[Callable[[SimEvent], None]] = []
        self.park_targets: dict[int, int] = {}
        self.last_request_time = 0.0
        for r in requests:
            self.add_request(r.time, r.src, r.target)

    # ------------------------------------------------------------ input
    def add_request(self, time: float, src: int, target: int, interactive: bool = False) -> int:
        """Schedule a destination call; returns the queue sequence number."""
        n = self.cfg.num_floors
        if not (0 <= src < n and 0 <= target < n) or src == target:
            raise ValueError(f"invalid request {src}->{target} for {n} floors")
        if time < self.now:
            raise ValueError("cannot schedule a request in the past")
        self._seq += 1
        heapq.heappush(self._pending, (time, self._seq, src, target, interactive))
        self.last_request_time = max(self.last_request_time, time)
        return self._seq

    def clear_pending(self) -> None:
        """Drop every scheduled (not yet arrived) request, e.g. when the GUI changes traffic."""
        self._pending.clear()

    def call_now(self, src: int, target: int, interactive: bool = True) -> Passenger:
        """Kiosk call at the current simulated time; processed immediately."""
        n = self.cfg.num_floors
        if not (0 <= src < n and 0 <= target < n) or src == target:
            raise ValueError(f"invalid request {src}->{target} for {n} floors")
        self.advance_to(self.now)
        return self._process_request(self.now, src, target, interactive)

    # ------------------------------------------------------ CarHooks API
    def passenger(self, pid: int) -> Passenger:
        return self.passengers[pid]

    def on_stop(self, record: StopRecord) -> None:
        self.stops.append(record)
        self._emit(SimEvent("stop", record.arrival_time, record.car_id, stop=record, floor=record.floor))

    def on_board(self, p: Passenger, car: Elevator, t: float) -> None:
        self._emit(SimEvent("board", t, car.car_id, passenger=p, floor=p.src))

    def on_alight(self, p: Passenger, car: Elevator, t: float) -> None:
        self._emit(SimEvent("alight", t, car.car_id, passenger=p, floor=p.target))

    def on_idle(self, car: Elevator, t: float) -> None:
        self.park_targets.pop(car.car_id, None)
        floor = self.dispatcher.parking_floor(car.car_id, self.view(), self.park_targets)
        if floor is not None:
            self.park_targets[car.car_id] = floor
            car.park(floor, t)
            self._emit(SimEvent("park", t, car.car_id, floor=floor))

    # ------------------------------------------------------------- core
    def view(self) -> BuildingView:
        pax = {pid: PassengerView(p.pid, p.request_time, p.src, p.target, p.board_time)
               for pid, p in self.passengers.items() if p.state != PassengerState.DELIVERED}
        return BuildingView(self.now, tuple(e.snapshot(self.now) for e in self.elevators), pax)

    def next_event_time(self) -> float:
        t_car = min((e.next_event_time() for e in self.elevators), default=INF)
        t_req = self._pending[0][0] if self._pending else INF
        return min(t_car, t_req)

    def step(self) -> bool:
        """Process the single next event. Returns False when nothing is left."""
        t_req = self._pending[0][0] if self._pending else INF
        car = min(self.elevators, key=lambda e: (e.next_event_time(), e.car_id))
        t_car = car.next_event_time()
        if t_car == INF and t_req == INF:
            return False
        if t_car <= t_req:
            self.now = max(self.now, t_car)
            car.on_event(self.now, self)
        else:
            t, _, src, dst, interactive = heapq.heappop(self._pending)
            self.now = max(self.now, t)
            self._process_request(self.now, src, dst, interactive)
        return True

    def advance_to(self, t: float) -> None:
        """Process every event up to time ``t`` and set the clock to ``t``."""
        while self.next_event_time() <= t:
            self.step()
        self.now = max(self.now, t)

    def _process_request(self, t: float, src: int, dst: int, interactive: bool) -> Passenger:
        pc = self.cfg.passengers
        weight = max(30.0, self.rng.gauss(pc.mean_weight_kg, pc.weight_stddev_kg))
        p = Passenger(self._next_pid, t, src, dst, weight, interactive)
        self._next_pid += 1
        self.passengers[p.pid] = p
        view = self.view()
        pv = view.passengers[p.pid]
        self.dispatcher.observe_request(pv)
        a: Assignment = self.dispatcher.assign(pv, view)
        car = self.elevators[a.car_id]
        p.car_id = a.car_id
        p.predicted_wait, p.predicted_journey = a.predicted_wait, a.predicted_journey
        self.park_targets.pop(a.car_id, None)
        car.apply_assignment(a, p, t, self)
        self._emit(SimEvent("request", t, a.car_id, passenger=p, floor=src))
        return p

    def _emit(self, ev: SimEvent) -> None:
        for fn in self.listeners:
            fn(ev)

    # -------------------------------------------------------------- batch
    @property
    def all_delivered(self) -> bool:
        return all(p.state == PassengerState.DELIVERED for p in self.passengers.values())

    def run(self) -> SimulationResult:
        """Run until every request is delivered (or the drain timeout expires)."""
        deadline = self.last_request_time + self.cfg.simulation.drain_timeout_s
        while self._pending or not self.all_delivered:
            t = self.next_event_time()
            if t == INF or t > deadline:
                break
            self.step()
        # let cars finish their current door cycle so the last stops are recorded
        while any(e.in_door_phase for e in self.elevators) and self.next_event_time() <= deadline:
            self.step()
        return self.result()

    def result(self) -> SimulationResult:
        ps = sorted(self.passengers.values(), key=lambda p: p.pid)
        return SimulationResult(ps, list(self.stops), compute_metrics(ps, self.elevators, self.now),
                                self.now, self.dispatcher.name,
                                not self._pending and self.all_delivered)
