"""Route evaluation and best-insertion search — the heart of the allocation method.

Algorithm: *Marginal-Cost Insertion* (MCI).  For every car and every feasible way
of inserting the new passenger's pickup and drop-off into that car's ordered stop
plan, the plan is simulated forward with the exact kinematic/door model and the
total cost of all passengers assigned to the car is computed.  The insertion with
the smallest *increase* in cost (over all cars) wins.

This module is pure (no simulator state) and is mirrored line-by-line by the C++
implementation in ``firmware/esp32_dispatcher/src/planner.cpp``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

from ..config import SimulationConfig
from ..kinematics import leg_directions, travel_time
from ..model import CarPhase, CarSnapshot, InsertionSpec, PassengerView, Stop

INF = math.inf
TIE_EPS = 1e-9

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
    w_route_end: float = 0.0
    monotone: bool = True
    served: frozenset[int] = frozenset()

    @classmethod
    def from_config(cls, cfg: SimulationConfig, car_index: int) -> "PlannerParams":
        e, o = cfg.elevators[car_index], cfg.dispatcher.objective
        return cls(
            floor_height=1.0, vmax=e.max_speed, accel=e.acceleration,
            t_open=e.door_open_s, t_close=e.door_close_s, t_board=e.boarding.mean,
            t_alight=e.boarding.mean, min_dwell=0.0, capacity=cfg.capacity(e),
            w_wait=o.wait_weight, w_ride=o.ride_weight,
            fair_threshold=o.fairness_threshold_s, fair_weight=o.fairness_weight,
            w_route_end=o.route_end_weight,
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
             prm: PlannerParams, now: float, target_pid: int = -1) -> PlanEvaluation:
    """Simulate ``plan`` from the car's current state; return cost and feasibility.

    Cost = sum over the car's passengers of w_wait*wait + w_ride*ride + fairness
    penalty, plus ``w_route_end`` times the plan's completion horizon.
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
        return up >= 0 and down >= 0 and up + down <= prm.capacity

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
    cost += prm.w_route_end * (t - now)
    return PlanEvaluation(True, cost, t, board, arrival)


@dataclass(frozen=True)
class InsertionResult:
    spec: InsertionSpec
    score: float                 # value minimised across cars
    marginal_cost: float
    predicted_board: float
    predicted_arrival: float


def best_insertion(car: CarSnapshot, plan: Sequence[_Stop], new: PassengerView,
                   pax: Mapping[int, PassengerView], prm: PlannerParams, now: float,
                   mode: int = MODE_MARGINAL) -> InsertionResult | None:
    """Exhaustively try every pickup/drop-off position in ``car``'s plan."""
    if not prm.serves(new.src, new.target):
        return None
    plan = list(plan)
    base = evaluate(car, plan, pax, prm, now)
    if not base.feasible:
        # Should not happen; treat the current plan as zero-cost baseline.
        base = PlanEvaluation(True, 0.0, now)
    src, dst, pid = new.src, new.target, new.pid
    n = len(plan)
    lo = 1 if car.serving else 0
    best: InsertionResult | None = None

    pickup_options: list[tuple[int, bool]] = []
    for i in range(n):
        if plan[i][0] == src:
            pickup_options.append((i, True))
    for i in range(lo, n + 1):
        if (i > 0 and plan[i - 1][0] == src) or (i < n and plan[i][0] == src):
            continue
        pickup_options.append((i, False))

    for pi, pmerge in pickup_options:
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
            if dmerge:
                f, pk, dr = plan1[dj]
                plan2 = plan1[:dj] + [(f, pk, dr + (pid,))] + plan1[dj + 1:]
            else:
                plan2 = plan1[:dj] + [(dst, (), (pid,))] + plan1[dj:]
            ev = evaluate(car, plan2, pax, prm, now, target_pid=pid)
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
