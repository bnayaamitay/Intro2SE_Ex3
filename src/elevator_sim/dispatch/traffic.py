"""Traffic-pattern learning and idle-car parking ("AI and traffic algorithms" feature).

``TrafficAnalyzer`` keeps a sliding window of recent requests and estimates the
call-arrival intensity per origin floor and the dominant traffic pattern
(up-peak / down-peak / inter-floor).  ``ParkingPolicy`` uses that demand map to
send idle cars where they shorten the expected response time to the next call,
allowing for the nearest car being busy (a reliability p-median).
"""

from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import dataclass
from typing import Iterable, Sequence

from ..config import SimulationConfig
from ..kinematics import rest_to_rest_time

MAX_CALLS = 512      # calls remembered inside the window (the size of the board's table)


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
    def __init__(self, floors: Iterable[int], lobby: int, window_s: float = 600.0,
                 lobby_prior: float = 1.0, uniform_prior: float = 0.2):
        self.floors = tuple(floors)
        self.lobby = lobby
        self.window_s = window_s
        self.lobby_prior = lobby_prior
        self.uniform_prior = uniform_prior
        self._first_time: float | None = None
        self._events: deque[tuple[float, int, int]] = deque(maxlen=MAX_CALLS)

    @classmethod
    def from_config(cls, cfg: SimulationConfig) -> "TrafficAnalyzer":
        p = cfg.dispatcher.parking
        return cls(cfg.floors, cfg.lobby, p.demand_window_s, p.lobby_prior_weight, p.uniform_prior_weight)

    def record(self, time: float, src: int, dst: int) -> None:
        if self._first_time is None:
            self._first_time = time
        self._events.append((time, src, dst))
        self._expire(time)

    def _expire(self, now: float) -> None:
        while self._events and self._events[0][0] < now - self.window_s:
            self._events.popleft()

    def calls_per_min(self, now: float) -> float:
        """Call rate over the window, or since the first call if that is more recent (at least a minute)."""
        self._expire(now)
        observed = max(now - (self._first_time or 0.0), 60.0)
        return 60.0 * len(self._events) / min(self.window_s, observed)

    def demand(self, now: float) -> dict[int, float]:
        """Relative call intensity per origin floor: recent calls plus a uniform and a lobby prior."""
        self._expire(now)
        w = {f: self.uniform_prior for f in self.floors}
        w[self.lobby] += self.lobby_prior
        for src, calls in Counter(src for _, src, _ in self._events).items():
            w[src] += calls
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


def _rounded(value: float) -> int:
    """Nearest integer, halves up (the same in C++, unlike ``round``)."""
    return math.floor(value + 0.5)


class ParkingPolicy:
    """Choose where a car without stops should wait: the expected response time to the next call.

    The k-th nearest car answers with probability (1-p) p^(k-1), over the ``NEAREST_OTHERS`` + 1 nearest
    cars.  All sums are integers (milliseconds, tenths of a call, thousandths), so Python and C++ agree
    exactly and equal floors tie exactly.
    """
    NEAREST_OTHERS = 3              # other cars that count for one floor
    UNSERVED_MS = 200_000           # response time of a car that does not serve the floor

    def __init__(self, analyzer: TrafficAnalyzer, cfg: SimulationConfig):
        self.analyzer = analyzer
        self.floors = cfg.floors
        self.served = [frozenset(e.floors) for e in cfg.elevators]
        p = cfg.dispatcher.parking
        self.busy_weight = p.busy_weight
        self.min_gain_ms = _rounded(1000.0 * p.min_gain_s)
        distances = range(cfg.floors[-1] - cfg.floors[0] + 1)
        self.travel_ms = [[_rounded(1000.0 * rest_to_rest_time(d, e.max_speed, e.acceleration)) for d in distances]
                          for e in cfg.elevators]
        self.shares = self._shares(p.unavailable_prob, min(len(cfg.elevators), self.NEAREST_OTHERS + 1))

    @staticmethod
    def _shares(unavailable: float, cars: int) -> list[int]:
        """Thousandths of the calls answered by the nearest, second nearest ... car (the last takes the rest)."""
        shares = [_rounded(1000.0 * (1.0 - unavailable) * unavailable ** k) for k in range(cars - 1)]
        return shares + [1000 - sum(shares)]

    def choose(self, car: int, here: int, others: Sequence[tuple[int, int, float]], now: float) -> int | None:
        """Floor to move ``car`` to, or ``None`` to leave it at (or on its way to) ``here``.

        ``others`` holds (car, floor, seconds) for the other cars: where each will be free, and how soon.
        """
        demand = self.analyzer.demand(now)
        weights = [_rounded(10.0 * demand[g]) for g in self.floors]
        rivals = [self._nearest(g, others) for g in self.floors]

        def score(floor: int) -> int:
            total = 0
            for g, weight, near in zip(self.floors, weights, rivals):
                times = sorted([*near, self._travel(car, floor, g)])
                total += weight * sum(share * ms for share, ms in zip(self.shares, times))
            return total

        best, best_score = None, score(here) - self.min_gain_ms * 1000 * sum(weights)
        for floor in self.floors:           # ascending; the first of equal floors wins
            if floor != here and floor in self.served[car]:
                value = score(floor)
                if value < best_score:
                    best, best_score = floor, value
        return best

    def _travel(self, car: int, start: int, floor: int) -> int:
        return self.travel_ms[car][abs(start - floor)] if floor in self.served[car] else self.UNSERVED_MS

    def _nearest(self, floor: int, others: Sequence[tuple[int, int, float]]) -> list[int]:
        """Response times (ms) of the other cars that would reach ``floor`` first."""
        times = [_rounded(1000.0 * (self.busy_weight * wait)) + self._travel(j, start, floor)
                 if floor in self.served[j] else self.UNSERVED_MS for j, start, wait in others]
        return sorted(times)[:self.NEAREST_OTHERS]
