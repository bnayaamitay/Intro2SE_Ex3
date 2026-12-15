"""Performance metrics of a simulation run."""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Sequence

from .model import Passenger, PassengerState

if TYPE_CHECKING:
    from .elevator import Elevator


@dataclass(frozen=True)
class Stat:
    mean: float
    median: float
    p95: float
    max: float

    @classmethod
    def of(cls, xs: Sequence[float]) -> "Stat":
        if not xs:
            return cls(0.0, 0.0, 0.0, 0.0)
        s = sorted(xs)
        p95 = s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]
        return cls(statistics.fmean(s), statistics.median(s), p95, s[-1])


@dataclass(frozen=True)
class Metrics:
    requests: int
    delivered: int
    left_behind: int
    wait: Stat
    ride: Stat
    journey: Stat
    total_journey_s: float          # the objective: sum of (arrival - request)
    prediction_mae_s: float         # |predicted journey - actual journey|
    stops_per_car: tuple[int, ...]
    distance_per_car_floors: tuple[float, ...]
    end_time_s: float
    door_obstructions: int = 0
    sensor_alarms: dict[str, int] = field(default_factory=dict)   # alarm name -> count

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        return (f"delivered {self.delivered}/{self.requests} | wait avg {self.wait.mean:.1f}s "
                f"p95 {self.wait.p95:.1f}s max {self.wait.max:.1f}s | journey avg "
                f"{self.journey.mean:.1f}s p95 {self.journey.p95:.1f}s | total "
                f"{self.total_journey_s:.0f}s | stops {sum(self.stops_per_car)}")


def compute_metrics(passengers: Sequence[Passenger], elevators: Sequence["Elevator"],
                    end_time: float) -> Metrics:
    persons = [p for p in passengers if p.state != PassengerState.LEFT_BEHIND]
    done = [p for p in persons if p.state == PassengerState.DELIVERED]
    waits = [p.board_time - (p.first_request_time if p.first_request_time is not None else p.request_time)
             for p in done]
    rides = [p.ride_time for p in done]
    journeys = [p.person_journey_time for p in done]
    errs = [abs(p.predicted_journey - p.journey_time) for p in done
            if p.predicted_journey is not None]
    return Metrics(
        requests=len(persons), delivered=len(done),
        left_behind=len(passengers) - len(persons),
        wait=Stat.of(waits), ride=Stat.of(rides), journey=Stat.of(journeys),
        total_journey_s=sum(journeys),
        prediction_mae_s=statistics.fmean(errs) if errs else 0.0,
        stops_per_car=tuple(e.stops_made for e in elevators),
        distance_per_car_floors=tuple(round(e.odometer, 3) for e in elevators),
        end_time_s=end_time,
        door_obstructions=sum(e.sensors.obstructions for e in elevators),
        sensor_alarms=_sum_counts(e.sensors.alarm_counts for e in elevators),
    )


def _sum_counts(counts) -> dict[str, int]:
    total: dict[str, int] = {}
    for c in counts:
        for name, n in c.items():
            total[name] = total.get(name, 0) + n
    return dict(sorted(total.items()))
