"""Allocation algorithms behind the class contract.

An ``Allocator`` sees exactly what the contract gives it:

* ``configure(ContractConfig)``  - once, before any request
* ``on_request(Request) -> Response`` - choose the car (final decision)
* ``on_state(ElevatorState)``    - floor + stop queue (+ persons/load) reports

``TwinAllocator`` keeps a **digital twin** of the building (a deterministic copy of
the simulator using mean boarding times).  For every call it evaluates every car by
asking "if this car got the call, how would its car controller insert it, and how
much would everyone's journey grow?" (Marginal-Cost Insertion), then mirrors the
decision in the twin.  ``ElevatorState`` reports re-synchronise the twin with
reality (random boarding times, foreign stop ordering, people left behind, parking,
lost reports, a car out of service) - see ``TwinSync``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, Collection

from ..config import Settings, SimulationConfig
from ..contract import ContractConfig, ElevatorState, Request, Response
from ..model import BuildingView, PassengerView
from .planner import (
    MODE_MARGINAL,
    MODE_SELFISH,
    MODE_WAIT_ONLY,
    TIE_EPS,
    InsertionResult,
    PlannerParams,
    best_insertion,
    to_internal,
)
from .sync import TwinSync, free_stops

if TYPE_CHECKING:
    from ..simulator import Simulation

MODES = {"mci": MODE_MARGINAL, "greedy": MODE_SELFISH, "nearest": MODE_WAIT_ONLY,
         "round_robin": MODE_MARGINAL}
MAX_LIVE = 128      # passengers the twin follows at once (the size of the board's table)
MAX_REMEMBERED = 256   # answered request_ids kept (the size of the board's ring)


@dataclass(frozen=True)
class CarScore:
    """What one car would cost for a call; all ``None`` when it is not eligible or was not considered."""
    elevator_id: str
    score: float | None
    marginal: float | None
    board: float | None
    arrival: float | None


@dataclass(frozen=True)
class Decision:
    """One allocation decision, reported by the allocator that took it."""
    request_id: str
    src: int
    dst: int
    mode: str                      # algorithm name
    source: str                    # "python", "host" (C++ build) or "esp32"
    winner: str
    cars: tuple[CarScore, ...]     # empty when the board cannot report its values (old firmware)


class Allocator(ABC):
    name = "abstract"
    decision_sink: Callable[[Decision], None] | None = None     # set by a display that wants the values

    @abstractmethod
    def configure(self, config: ContractConfig) -> None: ...

    @abstractmethod
    def on_request(self, req: Request) -> Response: ...

    @abstractmethod
    def on_state(self, state: ElevatorState) -> None: ...

    def close(self) -> None:
        """Release external resources."""


def choose_car(view: BuildingView, pv: PassengerView, params: list[PlannerParams], mode: int,
               only: int | None = None, trace: list | None = None, mu: float = 0.0,
               skip: Collection[int] = ()) -> tuple[int, InsertionResult] | None:
    """The allocation rule: best (car, insertion) by ``mode``; ties -> lower car index.

    ``trace`` receives ``(car index, insertion or None)`` for every car considered.  ``mu`` is the
    look-ahead weight (cost per second of route), ``skip`` holds cars that must not be used.
    """
    best = None
    for car in view.cars:
        if car.car_id in skip or (only is not None and car.car_id != only):
            continue
        res = best_insertion(car, to_internal(car.plan), pv, view.passengers,
                             params[car.car_id], view.now, mode, mu)
        if trace is not None:
            trace.append((car.car_id, res))
        if res is not None and (best is None or res.score < best[1].score - TIE_EPS):
            best = (car.car_id, res)
    return best


class TwinAllocator(Allocator):
    def __init__(self, settings: Settings | None = None, algorithm: str = "mci"):
        if algorithm not in MODES:
            raise ValueError(f"unknown algorithm {algorithm!r}; choose from {sorted(MODES)}")
        self.settings = settings or Settings()
        self.algorithm = algorithm
        self.name = algorithm
        self.mode = MODES[algorithm]
        self.twin: "Simulation | None" = None
        self._rr = 0
        self._answered: dict[str, int] = {}     # request_id -> car, oldest first
        self.corrections = 0

    def configure(self, config: ContractConfig) -> None:
        from ..simulator import Simulation
        s = self.settings
        s = replace(s, sensors=replace(s.sensors, door_obstruction_probability=0.0))
        cfg = SimulationConfig(config, s)
        self.cfg = cfg
        self.twin = Simulation(cfg, None, twin=True)
        self.sync = TwinSync(self.twin)
        self.params = PlannerParams.all_from_config(cfg)
        self._rr = 0
        self._answered.clear()

    def on_request(self, req: Request) -> Response:
        answered = self._answered.get(req.request_id)
        if answered is not None:            # asked again: same answer, no new passenger
            return self._respond(req, answered, [])
        tw = self.twin
        tw.advance_to(req.time_s)
        cars = self._candidates(req)
        only = None
        if self.algorithm == "round_robin":
            only = cars[self._rr % len(cars)]
            self._rr += 1
        trace: list = []
        if tw.live_passengers() >= MAX_LIVE or free_stops(tw) < 2:
            car = self._first_to_finish(cars) if only is None else only
            tw.traffic.record(req.time_s, req.src, req.dst)
        else:
            p = tw.register(req)
            view = tw.view()
            others = [e.car_id for e in tw.elevators if e.car_id not in cars]
            car, _ = choose_car(view, view.passengers[p.pid], self.params, self.mode, only,
                                trace, tw.look_ahead_weight(), others)
            tw.admit(p, car)
            tw.repark_others(car)
        self.sync.chosen(car)
        self._answered[req.request_id] = car
        if len(self._answered) > MAX_REMEMBERED:
            del self._answered[next(iter(self._answered))]
        return self._respond(req, car, trace)

    def _respond(self, req: Request, car: int, trace: list) -> Response:
        winner = self.cfg.elevators[car].id
        if self.decision_sink is not None:
            self._report(req, winner, trace)
        return Response(req.request_id, winner)

    def _candidates(self, req: Request) -> list[int]:
        """Cars that may get the call: they serve it and are not silent, unless all that serve it are."""
        eligible = [i for i, prm in enumerate(self.params) if prm.serves(req.src, req.dst)]
        if not eligible:
            raise RuntimeError(f"no elevator can serve {req.request_id}")
        silent = self.sync.silent()
        return [i for i in eligible if i not in silent] or eligible

    def _first_to_finish(self, cars: list[int]) -> int:
        """Answer when the passenger table is full: the car that completes its plan first (not tracked)."""
        return min(cars, key=lambda i: (self.twin.next_free(self.twin.elevators[i])[1], i))

    def _report(self, req: Request, winner: str, trace: list) -> None:
        results = dict(trace)
        cars = []
        for i, elevator in enumerate(self.cfg.elevators):
            res = results.get(i)
            values = (None,) * 4 if res is None else (
                res.score, res.marginal_cost, res.predicted_board, res.predicted_arrival)
            cars.append(CarScore(elevator.id, *values))
        self.decision_sink(Decision(req.request_id, req.src, req.dst, self.algorithm, "python", winner, tuple(cars)))

    def on_state(self, state: ElevatorState) -> None:
        car = self.cfg.building.elevator_index(state.elevator_id)
        if len(state.queue) > free_stops(self.twin) + len(self.twin.elevators[car].plan):
            return                          # does not fit in the board's stop table: ignored there, too
        if self.sync.report(car, state):
            self.corrections += 1


def create_allocator(cfg: SimulationConfig, algorithm: str | None = None,
                     transport: str | None = None) -> Allocator:
    """Factory: Python twin allocator, or the ESP32 / host C++ build over the contract."""
    algorithm = algorithm or cfg.dispatcher.algorithm
    transport = transport or cfg.remote.transport
    if transport != "none":
        from .remote import RemoteAllocator, make_transport
        return RemoteAllocator(cfg.settings, make_transport(cfg, transport), algorithm)
    return TwinAllocator(cfg.settings, algorithm)
