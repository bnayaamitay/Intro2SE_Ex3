"""Traffic-pattern learning and idle-car parking ("AI and traffic algorithms" feature).

``TrafficAnalyzer`` keeps a sliding window of recent requests and estimates the
call-arrival intensity per origin floor and the dominant traffic pattern
(up-peak / down-peak / inter-floor).  ``ParkingPolicy`` uses that demand map to
send idle cars to the floors where the next calls are most likely (a greedy
weighted k-median), which shortens the waiting time of future passengers.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from ..config import SimulationConfig
from ..model import BuildingView


@dataclass(frozen=True)
class TrafficSnapshot:
    rate_per_min: float
    up_share: float       # lobby -> upper floors
    down_share: float     # upper floors -> lobby
    inter_share: float

    @property
    def pattern(self) -> str:
        if self.rate_per_min == 0:
            return "idle"
        if self.up_share >= 0.6:
            return "up-peak"
        if self.down_share >= 0.6:
            return "down-peak"
        if self.inter_share >= 0.6:
            return "inter-floor"
        return "mixed"


class TrafficAnalyzer:
    def __init__(self, floors, lobby: int, window_s: float = 600.0,
                 lobby_prior: float = 1.0):
        self.floors = tuple(floors)
        self.lobby = lobby
        self.window_s = window_s
        self.lobby_prior = lobby_prior
        self._events: deque[tuple[float, int, int]] = deque()

    @classmethod
    def from_config(cls, cfg: SimulationConfig) -> "TrafficAnalyzer":
        p = cfg.dispatcher.parking
        return cls(cfg.floors, cfg.lobby, p.demand_window_s, p.lobby_prior_weight)

    def record(self, time: float, src: int, dst: int) -> None:
        self._events.append((time, src, dst))
        self._expire(time)

    def _expire(self, now: float) -> None:
        while self._events and self._events[0][0] < now - self.window_s:
            self._events.popleft()

    def demand(self, now: float) -> dict[int, float]:
        """Relative call intensity per origin floor (with a lobby prior and a uniform floor)."""
        self._expire(now)
        w = {f: 0.01 for f in self.floors}
        w[self.lobby] += self.lobby_prior
        for _, src, _ in self._events:
            w[src] += 1.0
        return w

    def snapshot(self, now: float) -> TrafficSnapshot:
        self._expire(now)
        n = len(self._events)
        if n == 0:
            return TrafficSnapshot(0.0, 0.0, 0.0, 0.0)
        up = sum(1 for _, s, _ in self._events if s == self.lobby)
        down = sum(1 for _, s, d in self._events if d == self.lobby and s != self.lobby)
        span = min(self.window_s, max(now, 1e-9))
        return TrafficSnapshot(60.0 * n / span, up / n, down / n, (n - up - down) / n)


class ParkingPolicy:
    """Choose where an idle car should wait, given the demand map and the other cars."""

    def __init__(self, analyzer: TrafficAnalyzer):
        self.analyzer = analyzer

    def choose(self, car_id: int, view: BuildingView, park_targets: dict[int, int],
               served: frozenset[int] | None = None) -> int | None:
        car = next(c for c in view.cars if c.car_id == car_id)
        weights = self.analyzer.demand(view.now)
        others: list[int] = []
        for c in view.cars:
            if c.car_id == car_id:
                continue
            if c.plan:
                others.append(c.plan[-1].floor)       # where the busy car will end up
            else:
                others.append(park_targets.get(c.car_id, c.floor))
        items = sorted(weights.items())

        def score(f: int) -> float:
            total = 0.0
            for g, w in items:
                d = abs(g - f)
                for o in others:
                    d = min(d, abs(g - o))
                total += w * d
            return total

        candidates = sorted(served) if served else [f for f, _ in items]
        best, best_sc = None, 0.0
        for f in candidates:                 # ascending floors; mirrored in C++
            sc = score(f)
            if (best is None or sc < best_sc - 1e-9
                    or (sc <= best_sc + 1e-9 and abs(f - car.floor) < abs(best - car.floor))):
                best, best_sc = f, sc
        return None if best == car.floor else best
