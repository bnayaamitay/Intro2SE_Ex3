"""Concrete allocation strategies: MCI (ours) and three baselines for comparison."""

from __future__ import annotations

from ..config import SimulationConfig
from ..model import Assignment, BuildingView, PassengerView
from .base import Dispatcher
from .planner import (MODE_MARGINAL, MODE_SELFISH, MODE_WAIT_ONLY, TIE_EPS,
                      InsertionResult, best_insertion, to_internal)


class InsertionDispatcher(Dispatcher):
    """Try every car, keep the insertion with the lowest score (ties -> lower car id)."""

    mode = MODE_MARGINAL

    def assign(self, p: PassengerView, view: BuildingView) -> Assignment:
        best: tuple[int, InsertionResult] | None = None
        for car in self._candidate_cars(p, view):
            res = best_insertion(car, to_internal(car.plan), p, view.passengers,
                                 self.params, view.now, self.mode)
            if res is not None and (best is None or res.score < best[1].score - TIE_EPS):
                best = (car.car_id, res)
        if best is None:
            raise RuntimeError(f"no feasible car for passenger {p.pid}")
        car_id, res = best
        return Assignment(car_id, res.spec, res.marginal_cost,
                          res.predicted_board - p.request_time,
                          res.predicted_arrival - p.request_time)

    def _candidate_cars(self, p: PassengerView, view: BuildingView):
        return view.cars


class MCIDispatcher(InsertionDispatcher):
    """Marginal-Cost Insertion: minimise the increase of everyone's journey cost."""
    name = "mci"
    mode = MODE_MARGINAL


class GreedyDispatcher(InsertionDispatcher):
    """Selfish: minimise only the new passenger's own journey time."""
    name = "greedy"
    mode = MODE_SELFISH


class NearestCarDispatcher(InsertionDispatcher):
    """Classic nearest-car: minimise the new passenger's waiting time (ETA to pickup)."""
    name = "nearest"
    mode = MODE_WAIT_ONLY


class RoundRobinDispatcher(InsertionDispatcher):
    """Cars take turns; best insertion inside the chosen car."""
    name = "round_robin"
    mode = MODE_MARGINAL

    def __init__(self, cfg: SimulationConfig, parking: bool | None = None):
        super().__init__(cfg, parking)
        self._next = 0

    def _candidate_cars(self, p: PassengerView, view: BuildingView):
        car = view.cars[self._next % len(view.cars)]
        self._next += 1
        return [car]


LOCAL_DISPATCHERS: dict[str, type[Dispatcher]] = {
    cls.name: cls for cls in (MCIDispatcher, GreedyDispatcher, NearestCarDispatcher,
                              RoundRobinDispatcher)
}


def create_dispatcher(cfg: SimulationConfig, algorithm: str | None = None,
                      transport: str | None = None, parking: bool | None = None) -> Dispatcher:
    """Factory: build the configured dispatcher, optionally delegating to the ESP32."""
    algorithm = algorithm or cfg.dispatcher.algorithm
    transport = transport or cfg.remote.transport
    if transport != "none":
        from .remote import RemoteDispatcher, make_transport
        return RemoteDispatcher(cfg, make_transport(cfg, transport), algorithm, parking)
    try:
        return LOCAL_DISPATCHERS[algorithm](cfg, parking)
    except KeyError:
        raise ValueError(f"unknown algorithm {algorithm!r}; choose from {sorted(LOCAL_DISPATCHERS)}")
