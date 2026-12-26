"""Route evaluation and best-insertion search — the heart of the allocation method.

Algorithm: *Marginal-Cost Insertion* (MCI).  For every car and every feasible way
of inserting the new passenger's pickup and drop-off into that car's ordered stop
plan, the *increase* in the total cost of all passengers assigned to the car is
computed with the exact kinematic/door model.  The smallest increase (over all cars)
wins.

Every leg after a stop starts at rest, so an inserted stop delays everything behind it
by one constant.  ``best_insertion`` uses this to price each insertion from a single
forward pass, O(n^2) per car; ``brute_force_insertion`` simulates every candidate plan
with ``evaluate`` instead.  It is the reference in the tests, and it handles the optional
``monotone_ride`` constraint, which depends on directions and not only on delays.

This module is pure (no simulator state).  The C++ implementation in
``firmware/esp32_dispatcher/src/planner.cpp`` follows the same order of operations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping, Sequence

from ..config import SimulationConfig
from ..kinematics import leg_directions, rest_to_rest_time, travel_time
from ..model import CarPhase, CarSnapshot, InsertionSpec, PassengerView, Stop

INF = math.inf
TIE_EPS = 1e-9
PICKUP_POSITIONS = 24    # a pickup may only go into the last positions of a plan (bounds the search)

# Cost modes
MODE_MARGINAL = 0    # MCI: increase of the car's total cost (new + delays to others)
MODE_SELFISH = 1     # greedy: new passenger's own journey cost only
MODE_WAIT_ONLY = 2   # nearest-car: new passenger's own waiting time only


@dataclass(frozen=True)
class PlannerParams:
    """Planning model of ONE car (cars may differ - contract ``Elevator``).

    Distances are in floors (``floor_height`` = 1).  Boarding and alighting use the
    contract's *mean* boarding time; the real (random) time is unknown when planning.
    """
    floor_height: float
    vmax: float
    accel: float
    t_open: float
    t_close: float
    t_board: float
    t_alight: float
    min_dwell: float
    capacity: int
    w_wait: float = 1.0
    w_ride: float = 1.0
    fair_threshold: float = 60.0
    fair_weight: float = 0.0
    monotone: bool = True
    served: frozenset[int] = frozenset()

    @classmethod
    def from_config(cls, cfg: SimulationConfig, car_index: int) -> "PlannerParams":
        e, o = cfg.elevators[car_index], cfg.dispatcher.objective
        return cls(
            floor_height=1.0, vmax=e.max_speed, accel=e.acceleration,
            t_open=e.door_open_s, t_close=e.door_close_s, t_board=e.boarding.mean,
            t_alight=e.boarding.mean, min_dwell=0.0, capacity=cfg.safe_capacity(e),
            w_wait=o.wait_weight, w_ride=o.ride_weight,
            fair_threshold=o.fairness_threshold_s, fair_weight=o.fairness_weight,
            monotone=cfg.dispatcher.constraints.monotone_ride,
            served=frozenset(e.floors),
        )

    @classmethod
    def all_from_config(cls, cfg: SimulationConfig) -> list["PlannerParams"]:
        return [cls.from_config(cfg, i) for i in range(len(cfg.elevators))]

    def serves(self, src: int, dst: int) -> bool:
        return not self.served or (src in self.served and dst in self.served)

    def dwell(self, n_alight: int, n_board: int) -> float:
        return max(self.min_dwell, n_alight * self.t_alight + n_board * self.t_board)


@dataclass(frozen=True)
class PlanEvaluation:
    feasible: bool
    cost: float = INF
    end_time: float = INF
    target_board: float | None = None
    target_arrival: float | None = None

    def target_cost(self, p: PassengerView, prm: PlannerParams) -> float:
        """Cost attributed to the tracked passenger alone (selfish modes)."""
        if self.target_board is None or self.target_arrival is None:
            return INF
        w = self.target_board - p.request_time
        return (prm.w_wait * w + prm.w_ride * (self.target_arrival - self.target_board)
                + _fair(w, prm))


INFEASIBLE = PlanEvaluation(False)

# Internal light-weight stop: (floor, pickups, dropoffs)
_Stop = tuple[int, tuple[int, ...], tuple[int, ...]]


def _fair(wait: float, prm: PlannerParams) -> float:
    over = wait - prm.fair_threshold
    return prm.fair_weight * over * over if over > 0 else 0.0


def to_internal(plan: Sequence[Stop]) -> list[_Stop]:
    return [(s.floor, tuple(s.pickups), tuple(s.dropoffs)) for s in plan if not s.park]


def evaluate(car: CarSnapshot, plan: Sequence[_Stop], pax: Mapping[int, PassengerView],
             prm: PlannerParams, now: float, target_pid: int = -1, mu: float = 0.0,
             check_capacity: bool = True) -> PlanEvaluation:
    """Simulate ``plan`` from the car's current state; return cost and feasibility.

    Cost = sum over the car's passengers of w_wait*wait + w_ride*ride + fairness
    penalty, plus ``mu`` times the plan's completion horizon.
    """
    h = prm.floor_height
    up = down = 0
    cost = 0.0
    board = arrival = None
    for pid in car.onboard:
        p = pax[pid]
        if p.direction > 0:
            up += 1
        else:
            down += 1
        tb = p.board_time if p.board_time is not None else now
        w = tb - p.request_time
        cost += prm.w_wait * w + _fair(w, prm) - prm.w_ride * tb

    def process(T_alight: float, T_board: float, stop: _Stop) -> bool:
        nonlocal up, down, cost, board, arrival
        for pid in stop[2]:
            p = pax[pid]
            if p.direction > 0:
                up -= 1
            else:
                down -= 1
            cost += prm.w_ride * T_alight
            if pid == target_pid:
                arrival = T_alight
        for pid in stop[1]:
            p = pax[pid]
            if p.direction > 0:
                up += 1
            else:
                down += 1
            w = T_board - p.request_time
            cost += prm.w_wait * w + _fair(w, prm) - prm.w_ride * T_board
            if pid == target_pid:
                board = T_board
        return up >= 0 and down >= 0 and (not check_capacity or up + down <= prm.capacity)

    t = now
    x, v = car.x, car.v
    k0 = 0
    if car.phase in (CarPhase.DOOR_OPENING, CarPhase.DWELL, CarPhase.DOOR_CLOSING):
        if not plan or plan[0][0] != car.floor:
            return INFEASIBLE
        s0 = plan[0]
        nd, nb = len(s0[2]), len(s0[1])
        if car.phase == CarPhase.DOOR_OPENING:
            T = car.phase_end
            if not process(T, T, s0):
                return INFEASIBLE
            t = T + prm.dwell(nd, nb) + prm.t_close
        elif car.phase == CarPhase.DWELL:
            if not process(now, now, s0):
                return INFEASIBLE
            t = car.phase_end + nd * prm.t_alight + nb * prm.t_board + prm.t_close
        else:  # DOOR_CLOSING
            if nd or nb:
                frac = min(1.0, (now - car.phase_start) / prm.t_close) if prm.t_close > 0 else 1.0
                T = now + frac * prm.t_open
                if not process(T, T, s0):
                    return INFEASIBLE
                t = T + prm.dwell(nd, nb) + prm.t_close
            else:
                t = car.phase_end
        x, v = car.floor * h, 0.0
        k0 = 1

    for k in range(k0, len(plan)):
        stop = plan[k]
        tx = stop[0] * h
        if prm.monotone and (up or down):
            for d in leg_directions(x, v, tx, prm.accel):
                if (d > 0 and down) or (d < 0 and up):
                    return INFEASIBLE
        t += travel_time(x, v, tx, prm.vmax, prm.accel)
        x, v = tx, 0.0
        T = t + prm.t_open
        if not process(T, T, stop):
            return INFEASIBLE
        t = T + prm.dwell(len(stop[2]), len(stop[1])) + prm.t_close

    if up or down:          # someone never gets off -> malformed plan
        return INFEASIBLE
    cost += mu * (t - now)
    return PlanEvaluation(True, cost, t, board, arrival)


@dataclass(frozen=True)
class InsertionResult:
    spec: InsertionSpec
    score: float                 # value minimised across cars
    marginal_cost: float
    predicted_board: float
    predicted_arrival: float


def _pickup_options(floors: Sequence[int], src: int, serving: bool) -> list[tuple[int, bool]]:
    """(index, merge) of every allowed pickup: join a stop at ``src``, or a new stop."""
    n = len(floors)
    oldest = max(0, n + 1 - PICKUP_POSITIONS)
    return ([(i, True) for i in range(oldest, n) if floors[i] == src]
            + [(i, False) for i in range(max(oldest, 1 if serving else 0), n + 1)
               if not (i > 0 and floors[i - 1] == src or i < n and floors[i] == src)])


def _loads(car: CarSnapshot, plan: Sequence[_Stop]) -> list[int]:
    """Persons on board when the car leaves each stop."""
    loads, load = [], len(car.onboard)
    for _, pickups, dropoffs in plan:
        load += len(pickups) - len(dropoffs)
        loads.append(load)
    return loads


@lru_cache(maxsize=None)
def _leg_time(floors: int, vmax: float, accel: float) -> float:
    """Rest-to-rest travel time over a whole number of floors (a table in C++)."""
    return rest_to_rest_time(floors, vmax, accel)


class _Route:
    """One forward pass over a car's plan: when it is where, who is delayed, and how full it is."""

    def __init__(self, car: CarSnapshot, plan: Sequence[_Stop], prm: PlannerParams, now: float):
        self.car, self.plan, self.prm, self.now = car, plan, prm, now
        self.floors = [stop[0] for stop in plan]
        self.exchange: list[float] = []         # doors open, people move
        self.leave: list[float] = []            # doors closed again
        for k, (floor, pickups, dropoffs) in enumerate(plan):
            if k == 0 and car.serving:
                opened, left = self._stop_in_service(len(dropoffs), len(pickups))
            else:
                opened = self.reach(k, floor)
                left = opened + prm.dwell(len(dropoffs), len(pickups)) + prm.t_close
            self.exchange.append(opened)
            self.leave.append(left)

    @property
    def end(self) -> float:
        return self.leave[-1] if self.leave else self.now

    def reach(self, i: int, floor: int) -> float:
        """Door-open time at ``floor`` when the car goes there after the first ``i`` stops."""
        if i:
            return self.leave[i - 1] + self.leg(self.floors[i - 1], floor) + self.prm.t_open
        height = floor * self.prm.floor_height
        return self.now + travel_time(self.car.x, self.car.v, height, self.prm.vmax, self.prm.accel) + self.prm.t_open

    def leg(self, a: int, b: int) -> float:
        return _leg_time(abs(a - b) * self.prm.floor_height, self.prm.vmax, self.prm.accel)

    def join(self, i: int) -> tuple[float, float]:
        """(exchange, leave) time of stop ``i`` with one more person boarding there."""
        _, pickups, dropoffs = self.plan[i]
        if i == 0 and self.car.serving:
            return self._stop_in_service(len(dropoffs), len(pickups) + 1)
        opened = self.exchange[i]
        return opened, opened + self.prm.dwell(len(dropoffs), len(pickups) + 1) + self.prm.t_close

    def _stop_in_service(self, n_alight: int, n_board: int) -> tuple[float, float]:
        """(exchange, leave) time of the stop where the doors are in use now."""
        car, prm, now = self.car, self.prm, self.now
        if car.phase == CarPhase.DWELL:
            return now, car.phase_end + n_alight * prm.t_alight + n_board * prm.t_board + prm.t_close
        if car.phase == CarPhase.DOOR_OPENING:
            opened = car.phase_end
        elif n_alight or n_board:               # the closing doors open again
            closed = min(1.0, (now - car.phase_start) / prm.t_close) if prm.t_close > 0 else 1.0
            opened = now + closed * prm.t_open
        else:
            return now, car.phase_end
        return opened, opened + prm.dwell(n_alight, n_board) + prm.t_close


def plan_end_time(car: CarSnapshot, plan: Sequence[_Stop], prm: PlannerParams, now: float) -> float:
    """When ``car`` has finished ``plan`` and closed its doors."""
    return _Route(car, plan, prm, now).end


class _Delays:
    """What it costs the passengers of a route when its stops from some index on are late."""

    def __init__(self, route: _Route, pax: Mapping[int, PassengerView], prm: PlannerParams):
        self.prm = prm
        n = len(route.plan)
        self.waits = [[route.exchange[k] - pax[pid].request_time for pid in route.plan[k][1]] for k in range(n)]
        self.rate = [0.0] * (n + 1)             # cost per second of delay of the stops k, k+1, ...
        self.longest = [0.0] * (n + 1)          # longest predicted wait of a pickup at the stops k, k+1, ...
        for k in range(n - 1, -1, -1):
            _, pickups, dropoffs = route.plan[k]
            self.rate[k] = (self.rate[k + 1] + prm.w_ride * len(dropoffs)
                            + (prm.w_wait - prm.w_ride) * len(pickups))
            self.longest[k] = max([self.longest[k + 1], *self.waits[k]])

    def cost(self, first: int, d1: float, second: int, d2: float) -> float:
        """The stops ``first`` .. ``second``-1 are ``d1`` late, the stops from ``second`` on ``d2``."""
        cost = d1 * (self.rate[first] - self.rate[second]) + d2 * self.rate[second]
        if self.longest[first] + max(0.0, d1, d2) > self.prm.fair_threshold:
            for k in range(first, len(self.waits)):
                delay = d1 if k < second else d2
                for wait in self.waits[k]:
                    cost += _fair(wait + delay, self.prm) - _fair(wait, self.prm)
        return cost


def best_insertion(car: CarSnapshot, plan: Sequence[_Stop], new: PassengerView,
                   pax: Mapping[int, PassengerView], prm: PlannerParams, now: float,
                   mode: int = MODE_MARGINAL, mu: float = 0.0) -> InsertionResult | None:
    """Cheapest pickup/drop-off position in ``car``'s plan; ``None`` if it does not serve both floors.

    ``mu`` is the cost per second until the route ends.  The load is checked along the new ride only, so
    riding alone at the end is always possible and a car that serves both floors always has an answer.
    """
    if not prm.serves(new.src, new.target):
        return None
    if prm.monotone:
        return brute_force_insertion(car, plan, new, pax, prm, now, mode, mu)
    src, dst, n = new.src, new.target, len(plan)
    route = _Route(car, plan, prm, now)
    floors, exchange, leave = route.floors, route.exchange, route.leave
    delays = _Delays(route, pax, prm)
    loads = _loads(car, plan)
    best: InsertionResult | None = None

    for i, joins in _pickup_options(floors, src, car.serving):
        # d1: delay of the stops ``first``, ``first``+1, ... caused by the pickup
        if joins:
            board, left = route.join(i)
            first, d1 = i + 1, left - leave[i]
        else:
            if (loads[i - 1] if i else len(car.onboard)) >= prm.capacity:
                continue
            board = route.reach(i, src)
            left = board + prm.dwell(0, 1) + prm.t_close
            first, d1 = i, (left + route.leg(src, floors[i]) + prm.t_open - exchange[i] if i < n else 0.0)
        full = next((k for k in range(i, n) if loads[k] >= prm.capacity), n)      # get off there at the latest
        wait = board - new.request_time

        options = [(j, True) for j in range(first, min(full + 1, n)) if floors[j] == dst]
        options += [(j, False) for j in range(first, full + 1)
                    if (j == first or floors[j - 1] != dst) and (j == n or floors[j] != dst)]
        for j, leaves_with_others in options:
            # d2: delay of the stops ``second``, ``second``+1, ... caused by the pickup and the drop-off
            if leaves_with_others:
                arrival = exchange[j] + d1
                n_alight, n_board = len(plan[j][2]), len(plan[j][1])
                second, d2 = j + 1, d1 + (prm.dwell(n_alight + 1, n_board) - prm.dwell(n_alight, n_board))
                end = leave[-1] + d2
            else:
                departure, start = (left, src) if j == first else (leave[j - 1] + d1, floors[j - 1])
                arrival = departure + route.leg(start, dst) + prm.t_open
                end = arrival + prm.dwell(1, 0) + prm.t_close
                second, d2 = j, 0.0
                if j < n:
                    d2 = end + route.leg(dst, floors[j]) + prm.t_open - exchange[j]
                    end = leave[-1] + d2
            own = prm.w_wait * wait + prm.w_ride * (arrival - board) + _fair(wait, prm)
            marginal = delays.cost(first, d1, second, d2) + own + mu * (end - route.end)
            score = marginal if mode == MODE_MARGINAL else own if mode == MODE_SELFISH else wait
            if best is None or score < best.score - TIE_EPS:
                spec = InsertionSpec(i, joins, j if joins else j + 1, leaves_with_others)
                best = InsertionResult(spec, score, marginal, board, arrival)
    return best


def brute_force_insertion(car: CarSnapshot, plan: Sequence[_Stop], new: PassengerView,
                          pax: Mapping[int, PassengerView], prm: PlannerParams, now: float,
                          mode: int = MODE_MARGINAL, mu: float = 0.0) -> InsertionResult | None:
    """Same result as ``best_insertion``, by simulating every candidate plan from start to end."""
    if not prm.serves(new.src, new.target):
        return None
    plan = list(plan)
    base = evaluate(car, plan, pax, prm, now, mu=mu, check_capacity=False)
    if not base.feasible:
        # Should not happen; treat the current plan as zero-cost baseline.
        base = PlanEvaluation(True, 0.0, now)
    src, dst, pid = new.src, new.target, new.pid
    loads = [len(car.onboard), *_loads(car, plan)]          # on arrival at each stop, and at the end
    best: InsertionResult | None = None

    for pi, pmerge in _pickup_options([s[0] for s in plan], src, car.serving):
        if pmerge:
            f, pk, dr = plan[pi]
            plan1 = plan[:pi] + [(f, pk + (pid,), dr)] + plan[pi + 1:]
        else:
            plan1 = plan[:pi] + [(src, (pid,), ())] + plan[pi:]
        m = len(plan1)
        drop_options: list[tuple[int, bool]] = []
        for j in range(pi + 1, m):
            if plan1[j][0] == dst:
                drop_options.append((j, True))
        for j in range(pi + 1, m + 1):
            if plan1[j - 1][0] == dst or (j < m and plan1[j][0] == dst):
                continue
            drop_options.append((j, False))
        for dj, dmerge in drop_options:
            before = dj if pmerge else dj - 1           # stops of the old plan before the drop-off
            if any(load >= prm.capacity for load in loads[pi + 1 if pmerge else pi:before + 1]):
                continue
            if dmerge:
                f, pk, dr = plan1[dj]
                plan2 = plan1[:dj] + [(f, pk, dr + (pid,))] + plan1[dj + 1:]
            else:
                plan2 = plan1[:dj] + [(dst, (), (pid,))] + plan1[dj:]
            ev = evaluate(car, plan2, pax, prm, now, pid, mu, check_capacity=False)
            if not ev.feasible:
                continue
            marginal = ev.cost - base.cost
            if mode == MODE_MARGINAL:
                score = marginal
            elif mode == MODE_SELFISH:
                score = ev.target_cost(new, prm)
            else:
                score = ev.target_board - new.request_time
            if best is None or score < best.score - TIE_EPS:
                best = InsertionResult(InsertionSpec(pi, pmerge, dj, dmerge), score,
                                       marginal, ev.target_board, ev.target_arrival)
    return best
