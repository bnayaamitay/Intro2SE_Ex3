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
reality (random boarding times, foreign stop ordering, people left behind) - see
``reconcile``.  The same logic runs in C++ on the ESP32.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Callable

from ..config import Settings, SimulationConfig
from ..contract import ContractConfig, ElevatorState, Request, Response
from ..model import CarPhase, PassengerState
from .planner import MODE_MARGINAL, MODE_SELFISH, MODE_WAIT_ONLY, TIE_EPS, PlannerParams, best_insertion, to_internal

MODES = {"mci": MODE_MARGINAL, "greedy": MODE_SELFISH, "nearest": MODE_WAIT_ONLY,
         "round_robin": MODE_MARGINAL}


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


def choose_car(view, pv, params: list[PlannerParams], mode: int, only: int | None = None,
               trace: list | None = None):
    """The allocation rule: best (car, insertion) by ``mode``; ties -> lower car index.

    ``trace`` receives ``(car index, insertion or None)`` for every car considered.
    """
    best = None
    for car in view.cars:
        if only is not None and car.car_id != only:
            continue
        res = best_insertion(car, to_internal(car.plan), pv, view.passengers,
                             params[car.car_id], view.now, mode)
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
        self.twin = None
        self._rr = 0
        self._last: dict[int, tuple[int, int | None]] = {}
        self.corrections = 0

    def configure(self, config: ContractConfig) -> None:
        from ..simulator import Simulation
        s = self.settings
        s = replace(s, sensors=replace(s.sensors, door_obstruction_probability=0.0))
        cfg = SimulationConfig(config, s)
        self.cfg = cfg
        self.twin = Simulation(cfg, None, twin=True)
        self.params = PlannerParams.all_from_config(cfg)
        self._rr = 0
        self._last = {}

    def on_request(self, req: Request) -> Response:
        tw = self.twin
        tw.advance_to(req.time_s)
        p = tw.register(req)
        view = tw.view()
        only = None
        if self.algorithm == "round_robin":
            eligible = [i for i, prm in enumerate(self.params) if prm.serves(req.src, req.dst)]
            only = eligible[self._rr % len(eligible)]
            self._rr += 1
        trace = None if self.decision_sink is None else []
        best = choose_car(view, view.passengers[p.pid], self.params, self.mode, only, trace)
        if best is None:
            raise RuntimeError(f"no elevator can serve {req.request_id}")
        tw.admit(p, best[0])
        winner = self.cfg.elevators[best[0]].id
        if trace is not None:
            self._report(req, winner, trace)
        return Response(req.request_id, winner)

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
        tw = self.twin
        tw.advance_to(state.time_s)
        i = self.cfg.building.elevator_index(state.elevator_id)
        if reconcile(tw, i, state, self._last.get(i)):
            self.corrections += 1
        self._last[i] = (state.floor, state.queue[0] if state.queue else None)


def reconcile(tw, i: int, st: ElevatorState, last: tuple[int, int | None] | None) -> bool:
    """Bring twin car ``i`` in line with a real report. Returns True if anything changed.

    Car motion is deterministic; only dwell times are random.  So the twin is
    re-timed at the moments that close a dwell - the *departure* from a stop and the
    car becoming *idle* - and its stop list is re-ordered to the reported ``queue``
    (which also handles simulators that order stops differently).

    Report kinds (``last`` = previous report's (floor, first queued floor)):
      departure  queue[0] != floor  and last == (floor, floor)
      idle       queue empty        and last == (floor, floor)
      arrival    queue[0] == floor  while the twin is not heading to / at that floor
    """
    car = tw.elevators[i]
    now = tw.now
    q = list(st.queue)
    at_stop_before = last is not None and last[0] == st.floor and last[1] == st.floor
    changed = _reorder(tw, car, q)

    if q and q[0] != st.floor and at_stop_before:                      # departure
        if car.in_door_phase and car.floor == st.floor:
            _finish_stop(tw, car, now)
            if car.plan:
                car._start_motion(now, car.plan[0].floor)
            changed = True
        elif car.phase == CarPhase.MOVING and car.profile is not None and \
                car.profile.x0 == float(st.floor) and car.profile.v0 == 0.0 and car.profile_start != now:
            car.profile_start = now
            car.phase_start, car.phase_end = now, now + car.profile.duration
            changed = True
        elif car.phase == CarPhase.IDLE and car.plan:
            car.floor = st.floor
            car._start_motion(now, car.plan[0].floor)
            changed = True
    elif not q and at_stop_before:                                      # idle
        if car.in_door_phase and car.floor == st.floor:
            _finish_stop(tw, car, now)
            changed = True
        if car.phase == CarPhase.IDLE and car.park_delay is not None and not car.plan \
                and car.park_check_at is not None and car.park_check_at != now + car.park_delay:
            car.park_check_at = now + car.park_delay
            changed = True
    elif q and q[0] == st.floor:                                        # arrival?
        heading = car.phase == CarPhase.MOVING and car.profile is not None \
            and car.profile.target == float(st.floor)
        there = car.phase != CarPhase.MOVING and car.floor == st.floor
        if not heading and not there:
            car.profile = None
            car.floor = st.floor
            car._set_phase(CarPhase.IDLE, now, float("inf"))
            car._open_doors(now)
            changed = True
        elif there and car.phase == CarPhase.IDLE:
            car._open_doors(now)
            changed = True
    if car.phase == CarPhase.MOVING and car.plan and car.profile is not None \
            and car.profile.target != float(car.plan[0].floor):
        car._start_motion(now, car.plan[0].floor)
        changed = True
    if changed:
        _sanitize(tw, i, car)
    return changed


def _finish_stop(tw, car, now: float) -> None:
    """The real car already left: complete the twin's current stop immediately."""
    if car.phase == CarPhase.DOOR_OPENING and car.plan:
        car._exchange(car.plan[0], now, tw)
    if car.plan and car.plan[0].floor == car.floor and not (car.plan[0].pickups or car.plan[0].dropoffs):
        car.plan.pop(0)
    car._current_stop = None
    car._set_phase(CarPhase.IDLE, now, float("inf"))
    car.park_check_at = now + car.park_delay if (car.park_delay is not None and not car.plan) else None


def _reorder(tw, car, q: list[int]) -> bool:
    """Make the twin's stop floors equal the reported queue."""
    if [s.floor for s in car.plan] == q:
        return False
    from ..model import Stop
    old, new, used = car.plan, [], set()
    for f in q:
        k = next((k for k, s in enumerate(old) if k not in used and s.floor == f), None)
        if k is None:
            new.append(Stop(f))
        else:
            used.add(k)
            new.append(old[k])
    now = tw.now
    for k, s in enumerate(old):
        if k in used:
            continue
        for pid in s.pickups:               # already picked up in reality
            p = tw.passengers[pid]
            if p.state == PassengerState.WAITING:
                p.state, p.board_time = PassengerState.RIDING, now
                car.onboard[pid] = p
        for pid in s.dropoffs:              # already delivered in reality
            p = car.onboard.pop(pid, None) or tw.passengers[pid]
            p.state, p.arrival_time = PassengerState.DELIVERED, now
    if car.in_door_phase and old and (not new or new[0] is not old[0]):
        car._current_stop = None            # the stop being served is over in reality
        car._set_phase(CarPhase.IDLE, now, float("inf"))
    car.plan = new
    return True


def _sanitize(tw, i: int, car) -> None:
    """Keep the twin plan valid for the planner after a correction."""
    seen: set[int] = set(car.onboard)
    for s in car.plan:
        s.pickups[:] = [pid for pid in s.pickups
                        if tw.passengers[pid].state == PassengerState.WAITING and pid not in seen]
        seen.update(s.pickups)
        s.dropoffs[:] = [pid for pid in s.dropoffs if pid in seen]
        seen.difference_update(s.dropoffs)
    from ..model import Stop
    for pid in sorted(seen):                # riders without a drop-off: add one at the end
        f = tw.passengers[pid].target
        if car.plan and car.plan[-1].floor == f:
            car.plan[-1].dropoffs.append(pid)
        else:
            car.plan.append(Stop(f, [], [pid]))
    for s in car.plan:                      # canonical order (the C++ twin iterates by pid)
        s.pickups.sort()
        s.dropoffs.sort()


def create_allocator(cfg: SimulationConfig, algorithm: str | None = None,
                     transport: str | None = None) -> Allocator:
    """Factory: Python twin allocator, or the ESP32 / host C++ build over the contract."""
    algorithm = algorithm or cfg.dispatcher.algorithm
    transport = transport or cfg.remote.transport
    if transport != "none":
        from .remote import RemoteAllocator, make_transport
        return RemoteAllocator(cfg.settings, make_transport(cfg, transport), algorithm)
    return TwinAllocator(cfg.settings, algorithm)
