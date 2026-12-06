"""Dispatcher interface (Strategy pattern) shared by local and remote allocators."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..config import SimulationConfig
from ..model import Assignment, BuildingView, PassengerView
from .planner import PlannerParams
from .traffic import ParkingPolicy, TrafficAnalyzer


class Dispatcher(ABC):
    """Assigns every new destination call to exactly one car, immediately (online)."""

    name: str = "abstract"

    def __init__(self, cfg: SimulationConfig, parking: bool | None = None):
        self.cfg = cfg
        self.params = PlannerParams.from_config(cfg)
        self.traffic = TrafficAnalyzer.from_config(cfg)
        self.parking_enabled = cfg.dispatcher.parking.enabled if parking is None else parking
        self._parking = ParkingPolicy(self.traffic)

    def observe_request(self, p: PassengerView) -> None:
        """Feed the traffic analyzer (called for every request before ``assign``)."""
        self.traffic.record(p.request_time, p.src, p.target)

    @abstractmethod
    def assign(self, p: PassengerView, view: BuildingView) -> Assignment:
        """Return the car and the plan insertion for passenger ``p``."""

    def parking_floor(self, car_id: int, view: BuildingView, park_targets: dict[int, int]) -> int | None:
        """Floor an idle car should move to, or ``None`` to stay put."""
        if not self.parking_enabled:
            return None
        return self._parking.choose(car_id, view, park_targets)

    def close(self) -> None:
        """Release external resources (sockets, processes)."""
