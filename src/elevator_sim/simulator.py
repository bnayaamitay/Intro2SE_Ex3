"""Discrete-event building simulation that talks to the allocation algorithm ONLY
through the class contract: it sends ``Request`` and ``ElevatorState`` messages and
receives ``Response`` messages (which car serves the call).

Responsibilities that the contract leaves to the building side live here:

* **car controller** - once a car is chosen, the car orders its own stops
  (cheapest insertion into its plan, the same model the MCI algorithm uses);
* **building management** - idle cars park where demand is expected, and are
  reconsidered after every assignment;
* **randomness** - every person's boarding time and weight are drawn from the
  contract ``seed`` *in request order*, so all algorithms face identical passengers.

Time advances from event to event, so all timestamps are exact.
"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterable

from .config import SimulationConfig
from .contract import ContractError, ElevatorState, Request, validate_request, validate_response
from .dispatch.planner import MODE_MARGINAL, PlannerParams, best_insertion, plan_end_time, to_internal
from .dispatch.traffic import ParkingPolicy, TrafficAnalyzer
from .elevator import Elevator, StopRecord
from .metrics import Metrics, compute_metrics
from .model import BuildingView, CarPhase, Passenger, PassengerState, PassengerView

if TYPE_CHECKING:
    from .dispatch.allocator import Allocator

INF = math.inf
REPORT_PHASES = (CarPhase.DOOR_OPENING, CarPhase.MOVING, CarPhase.IDLE)
MAX_REPARK = 8              # cars whose parking floor is decided again after one call (bounds the board's work)


@dataclass
class SimEvent:
    """Notification for observers (GUI, loggers)."""
    kind: str               # request | board | alight | left | stop | park
    time: float
    car_id: int | None = None
    passenger: Passenger | None = None
    stop: StopRecord | None = None
    floor: int | None = None


@dataclass
class OutputEvent:
    """One row of the contract ``output.csv``."""
    request_id: str
    time_s: float
    src: int
    dst: int
    elevator_id: str
    event: str              # ASSIGN | PICKUP | DROPOFF (| STOP, added by io_formats)
    floor: int


@dataclass
class SimulationResult:
    passengers: list[Passenger]
    stops: list[StopRecord]
    events: list[OutputEvent]
    metrics: Metrics
    end_time: float
    algorithm: str
    completed: bool
    elevator_ids: tuple[str, ...] = field(default_factory=tuple)


class Simulation:
    def __init__(self, cfg: SimulationConfig, allocator: "Allocator | None",
                 requests: Iterable[Request] = (), *, twin: bool = False):
        """``twin=True`` builds the deterministic internal model used by allocators:
        mean boarding times, no weight limit, no sensor randomness."""
        self.cfg = cfg
        self.allocator = allocator
        self.twin = twin
        self.rng = random.Random(cfg.seed)
        park = cfg.dispatcher.parking
        park_delay = park.idle_delay_s if park.enabled else None
        self.elevators = [Elevator(i, cfg, random.Random(cfg.seed * 31 + i), park_delay,
                                   enforce_weight=not twin)
                          for i in range(len(cfg.elevators))]
        self.params = PlannerParams.all_from_config(cfg)
        self.traffic = TrafficAnalyzer.from_config(cfg)
        self._parking = ParkingPolicy(self.traffic, cfg)
        self.auto_park = True       # a twin turns this off when the real building does not park
        self.expect_report: Callable[[int, float], None] | None = None      # twin: a real car should report now
        self.now = 0.0
        self.passengers: dict[int, Passenger] = {}
        self.by_request_id: dict[str, Passenger] = {}
        self.stops: list[StopRecord] = []
        self.events: list[OutputEvent] = []
        self._pending: list[tuple[float, int, Request, bool, float | None]] = []
        self._seq = 0
        self._next_pid = 0
        self._auto_id = 0
        self.listeners: list[Callable[[SimEvent], None]] = []
        self._recall: dict[int, list[Passenger]] = {}
        self.last_request_time = 0.0
        if allocator is not None:
            allocator.configure(cfg.contract)
        for r in requests:
            self.add_request(r)

    # ------------------------------------------------------------ input
    def add_request(self, req: Request, interactive: bool = False,
                    first_time: float | None = None) -> None:
        validate_request(req, self.cfg.building)
        if req.time_s < self.now:
            raise ValueError("cannot schedule a request in the past")
        if req.request_id in self.by_request_id:
            raise ContractError(f"duplicate request_id {req.request_id}")
        self._seq += 1
        heapq.heappush(self._pending, (req.time_s, self._seq, req, interactive, first_time))
        self.last_request_time = max(self.last_request_time, req.time_s)

    def new_request_id(self, prefix: str = "K") -> str:
        self._auto_id += 1
        return f"{prefix}{self._auto_id:04d}"

    def clear_pending(self) -> None:
        """Drop every scheduled (not yet arrived) request, e.g. when the GUI changes traffic."""
        self._pending.clear()

    def call_now(self, src: int, dst: int, interactive: bool = True) -> Passenger:
        """Kiosk call at the current simulated time; processed immediately."""
        self.advance_to(self.now)
        req = Request(self.now, self.new_request_id("K"), src, dst)
        validate_request(req, self.cfg.building)
        return self._process_request(req, interactive, None)

    # ------------------------------------------------------ CarHooks API
    def passenger(self, pid: int) -> Passenger:
        return self.passengers[pid]

    def on_stop(self, record: StopRecord) -> None:
        self.stops.append(record)
        self._emit(SimEvent("stop", record.arrival_time, record.car_id, stop=record, floor=record.floor))

    def on_board(self, p: Passenger, car: Elevator, t: float) -> None:
        self.events.append(OutputEvent(p.request_id, t, p.src, p.target, car.name, "PICKUP", p.src))
        self._emit(SimEvent("board", t, car.car_id, passenger=p, floor=p.src))

    def on_alight(self, p: Passenger, car: Elevator, t: float) -> None:
        self.events.append(OutputEvent(p.request_id, t, p.src, p.target, car.name, "DROPOFF", p.target))
        self._emit(SimEvent("alight", t, car.car_id, passenger=p, floor=p.target))

    def on_left_behind(self, p: Passenger, car: Elevator, t: float) -> None:
        """Contract section 9: the person calls again with a new request_id.

        They press the kiosk again once the full car has closed its doors and left
        (calling earlier would just be merged into the same full stop again)."""
        p.state = PassengerState.LEFT_BEHIND
        self._emit(SimEvent("left", t, car.car_id, passenger=p, floor=p.src))
        if not self.twin:
            self._recall.setdefault(car.car_id, []).append(p)

    def _flush_recalls(self, car: Elevator) -> None:
        for p in self._recall.pop(car.car_id, []):
            first = p.first_request_time if p.first_request_time is not None else p.request_time
            again = Request(self.now, f"{p.request_id}.r", p.src, p.target)
            while again.request_id in self.by_request_id:
                again = Request(self.now, again.request_id + "r", p.src, p.target)
            self.add_request(again, p.interactive, first)

    def on_idle(self, car: Elevator, t: float) -> None:
        if self.auto_park:
            self.try_park(car)

    # ---------------------------------------------------------- parking
    def try_park(self, car: Elevator) -> bool:
        """Send a car without stops to a better waiting floor, if there is one. Returns True if it moves."""
        others = [(e.car_id, *self.next_free(e)) for e in self.elevators if e is not car]
        floor = self._parking.choose(car.car_id, self.next_free(car)[0], others, self.now)
        if floor is None:
            return False
        car.park(floor, self.now)
        self._emit(SimEvent("park", self.now, car.car_id, floor=floor))
        return True

    def next_free(self, car: Elevator) -> tuple[int, float]:
        """(floor, seconds from now) where and when ``car`` has nothing left to do."""
        if car.plan:
            snap = car.snapshot(self.now)
            end = plan_end_time(snap, to_internal(snap.plan), self.params[car.car_id], self.now)
            return car.plan[-1].floor, end - self.now
        return (car.floor if car.park_target is None else car.park_target), 0.0

    def repark_others(self, busy_id: int) -> list[Elevator]:
        """After an assignment to ``busy_id``: decide again where the free cars wait. Returns the cars sent off."""
        if not self.auto_park:
            return []
        free = [e for e in self.elevators
                if e.car_id != busy_id and e.park_delay is not None and not e.plan and e.park_check_at is None]
        return [e for e in free[:MAX_REPARK] if self.try_park(e)]

    # ------------------------------------------------------------- core
    def view(self) -> BuildingView:
        pax = {pid: PassengerView(p.pid, p.request_time, p.src, p.target, p.board_time)
               for pid, p in self.passengers.items()
               if p.state in (PassengerState.WAITING, PassengerState.RIDING)}
        return BuildingView(self.now, tuple(e.snapshot(self.now) for e in self.elevators), pax)

    def live_passengers(self) -> int:
        """People waiting for a car or riding in one."""
        return sum(p.state in (PassengerState.WAITING, PassengerState.RIDING) for p in self.passengers.values())

    def next_event_time(self) -> float:
        t_car = min((e.next_event_time() for e in self.elevators), default=INF)
        t_req = self._pending[0][0] if self._pending else INF
        return min(t_car, t_req)

    @property
    def next_request_time(self) -> float:
        """Arrival time of the next scheduled request (infinity when none is scheduled)."""
        return self._pending[0][0] if self._pending else INF

    @property
    def outstanding(self) -> bool:
        """Is a request still scheduled, waiting to call again, or not yet delivered?"""
        return bool(self._pending or self._recall or not self.all_delivered)

    def next_request(self) -> Request | None:
        """The scheduled request that ``step()`` will process next (``None`` if a car event comes first)."""
        if not self._pending:
            return None
        t_car = min((e.next_event_time() for e in self.elevators), default=INF)
        return self._pending[0][2] if self._pending[0][0] < t_car else None

    def step(self) -> bool:
        """Process the single next event. Returns False when nothing is left."""
        t_req = self._pending[0][0] if self._pending else INF
        car = min(self.elevators, key=lambda e: (e.next_event_time(), e.car_id))
        t_car = car.next_event_time()
        if t_car == INF and t_req == INF:
            return False
        if t_car <= t_req:
            self.now = max(self.now, t_car)
            before = car.phase
            car.on_event(self.now, self)
            if car.phase != before and car.phase in REPORT_PHASES:
                self._report(car)            # arrival, departure, idle
                if self.expect_report is not None and (car.plan or before == CarPhase.DOOR_CLOSING):
                    self.expect_report(car.car_id, self.now)     # (parking moves are only predictions)
            if before == CarPhase.DOOR_CLOSING and car.phase in (CarPhase.MOVING, CarPhase.IDLE) \
                    and car.car_id in self._recall:
                self._flush_recalls(car)     # people left behind call again
        else:
            _, _, req, interactive, first = heapq.heappop(self._pending)
            self.now = max(self.now, req.time_s)
            self._process_request(req, interactive, first)
        return True

    def advance_to(self, t: float) -> None:
        """Process every event up to time ``t`` and set the clock to ``t``."""
        while self.next_event_time() <= t:
            self.step()
        self.now = max(self.now, t)

    def register(self, req: Request, interactive: bool = False,
                 first_time: float | None = None) -> Passenger:
        """Create the passenger record (draws its boarding-time factor and weight)."""
        z = self.rng.gauss(0.0, 1.0)
        pc = self.cfg.passengers
        weight = max(30.0, self.rng.gauss(pc.mean_weight_kg, pc.weight_stddev_kg))
        p = Passenger(self._next_pid, req.time_s, req.src, req.dst, weight_kg=weight, interactive=interactive,
                      request_id=req.request_id, first_request_time=first_time, board_z=z)
        self._next_pid += 1
        self.passengers[p.pid] = p
        self.by_request_id[req.request_id] = p
        self.traffic.record(req.time_s, req.src, req.dst)
        return p

    def look_ahead_weight(self) -> float:
        """Cost of one second of route: occupied cars are scarcer when more calls arrive per car."""
        o = self.cfg.dispatcher.objective
        return o.route_end_weight + o.route_end_load_weight * self.traffic.calls_per_min(self.now) / len(self.elevators)

    def admit(self, p: Passenger, car_id: int) -> None:
        """Car controller: the chosen car inserts the passenger into its own stop plan."""
        car = self.elevators[car_id]
        spec = car.spec
        p.board_s = spec.boarding.mean if self.twin else spec.boarding.sample(p.board_z)
        view = self.view()
        snap = view.cars[car_id]
        res = best_insertion(snap, to_internal(snap.plan), view.passengers[p.pid], view.passengers,
                             self.params[car_id], self.now, MODE_MARGINAL, self.look_ahead_weight())
        if res is None:
            raise ContractError(f"{spec.id} cannot serve {p.src}->{p.target}")
        p.car_id = car_id
        p.predicted_wait = res.predicted_board - p.request_time
        p.predicted_journey = res.predicted_arrival - p.request_time
        car.insert(p, res.spec, self.now, self)

    def _process_request(self, req: Request, interactive: bool, first: float | None) -> Passenger:
        p = self.register(req, interactive, first)
        assert self.allocator is not None, "a twin simulation is driven by its allocator"
        resp = self.allocator.on_request(req)
        spec = validate_response(resp, req, self.cfg.building)
        car_id = self.cfg.building.elevator_index(spec.id)
        self.admit(p, car_id)
        self.events.append(OutputEvent(req.request_id, req.time_s, req.src, req.dst, spec.id, "ASSIGN", req.src))
        self._emit(SimEvent("request", self.now, car_id, passenger=p, floor=req.src))
        moved = self.repark_others(car_id)
        for car in [self.elevators[car_id], *moved]:
            self._report(car)
        return p

    def _report(self, car: Elevator) -> None:
        if self.allocator is not None:
            self.allocator.on_state(car.state(self.now))

    def _emit(self, ev: SimEvent) -> None:
        for fn in self.listeners:
            fn(ev)

    # -------------------------------------------------------------- batch
    @property
    def all_delivered(self) -> bool:
        return all(p.state in (PassengerState.DELIVERED, PassengerState.LEFT_BEHIND)
                   for p in self.passengers.values())

    def run(self) -> SimulationResult:
        """Run until every request is delivered (or the drain timeout expires)."""
        while self.outstanding:
            t = self.next_event_time()
            if t == INF or t > self.last_request_time + self.cfg.simulation.drain_timeout_s:
                break
            self.step()
        # let cars finish their current door cycle so the last stops are recorded
        while any(e.in_door_phase for e in self.elevators) and self.next_event_time() < INF:
            self.step()
        return self.result()

    def result(self) -> SimulationResult:
        ps = sorted(self.passengers.values(), key=lambda p: p.pid)
        name = self.allocator.name if self.allocator is not None else "twin"
        return SimulationResult(ps, list(self.stops), list(self.events),
                                compute_metrics(ps, self.elevators, self.now), self.now, name,
                                not self._pending and self.all_delivered,
                                tuple(e.name for e in self.elevators))


def elevator_state_of(sim: Simulation, car_id: int) -> ElevatorState:
    return sim.elevators[car_id].state(sim.now)
