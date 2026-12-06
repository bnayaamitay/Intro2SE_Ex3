"""Core domain objects shared by the simulator, the dispatchers and the protocol."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum, IntEnum

from .contract import Request  # noqa: F401  (re-exported: one line of requests.csv)


class CarPhase(IntEnum):
    """Elevator car state machine phases (numeric values are part of the wire protocol)."""
    IDLE = 0          # at rest on a floor, doors closed
    MOVING = 1
    DOOR_OPENING = 2
    DWELL = 3         # doors open, passengers alight / board
    DOOR_CLOSING = 4


DOOR_PHASES = (CarPhase.DOOR_OPENING, CarPhase.DWELL, CarPhase.DOOR_CLOSING)


class PassengerState(Enum):
    WAITING = "waiting"
    RIDING = "riding"
    DELIVERED = "delivered"
    LEFT_BEHIND = "left_behind"   # car arrived full; the person called again (new request)


@dataclass
class Passenger:
    """A request that entered the system, with its life-cycle timestamps.

    ``pid`` is the internal index; ``request_id`` the contract id (e.g. ``"R0007"``).
    ``board_s`` is this person's actual boarding (= alighting) time, drawn once per
    request so that every algorithm faces exactly the same passengers.
    """
    pid: int
    request_time: float
    src: int
    target: int
    weight_kg: float = 75.0
    request_id: str = ""
    board_s: float = 1.0
    first_request_time: float | None = None   # original call time if this is a repeat call
    board_z: float = 0.0                       # standard-normal draw behind board_s
    interactive: bool = False           # created from the GUI kiosk
    car_id: int | None = None
    state: PassengerState = PassengerState.WAITING
    board_time: float | None = None
    arrival_time: float | None = None
    predicted_wait: float | None = None
    predicted_journey: float | None = None

    @property
    def direction(self) -> int:
        return 1 if self.target > self.src else -1

    @property
    def wait_time(self) -> float | None:
        return None if self.board_time is None else self.board_time - self.request_time

    @property
    def journey_time(self) -> float | None:
        return None if self.arrival_time is None else self.arrival_time - self.request_time

    @property
    def person_journey_time(self) -> float | None:
        """Journey from the person's FIRST call (counts time lost to a full car)."""
        t0 = self.first_request_time if self.first_request_time is not None else self.request_time
        return None if self.arrival_time is None else self.arrival_time - t0

    @property
    def ride_time(self) -> float | None:
        if self.arrival_time is None or self.board_time is None:
            return None
        return self.arrival_time - self.board_time


@dataclass
class Stop:
    """A planned stop of a car: who boards and who alights there.

    ``park`` stops are pre-emptible repositioning targets with no passengers;
    doors do not open at a park stop.
    """
    floor: int
    pickups: list[int] = field(default_factory=list)
    dropoffs: list[int] = field(default_factory=list)
    park: bool = False

    def copy(self) -> "Stop":
        return Stop(self.floor, list(self.pickups), list(self.dropoffs), self.park)


# --------------------------------------------------------------- snapshots
@dataclass(frozen=True)
class PassengerView:
    pid: int
    request_time: float
    src: int
    target: int
    board_time: float | None  # None while waiting

    @property
    def direction(self) -> int:
        return 1 if self.target > self.src else -1


@dataclass(frozen=True)
class CarSnapshot:
    """Everything a dispatcher may know about one car at time ``now``.

    In door phases ``plan[0]`` is the stop currently being served at ``floor``.
    """
    car_id: int
    phase: CarPhase
    floor: int                  # current floor (at rest) or last floor passed
    x: float                    # position [m]
    v: float                    # signed velocity [m/s]
    phase_start: float
    phase_end: float
    onboard: tuple[int, ...]
    plan: tuple[Stop, ...]      # excludes park stops

    @property
    def serving(self) -> bool:
        return self.phase in DOOR_PHASES


@dataclass(frozen=True)
class BuildingView:
    now: float
    cars: tuple[CarSnapshot, ...]
    passengers: dict[int, PassengerView]


@dataclass(frozen=True)
class InsertionSpec:
    """Where a new passenger is inserted into a plan.

    ``pickup_index``/``pickup_merge``: merge into stop ``i`` or insert a new stop at ``i``.
    ``dropoff_*`` refer to the plan *after* the pickup insertion.
    """
    pickup_index: int
    pickup_merge: bool
    dropoff_index: int
    dropoff_merge: bool


@dataclass(frozen=True)
class Assignment:
    car_id: int
    spec: InsertionSpec
    cost: float
    predicted_wait: float
    predicted_journey: float


def apply_insertion(plan: list[Stop], pid: int, src: int, dst: int, spec: InsertionSpec) -> list[Stop]:
    """Return a new plan with passenger ``pid`` inserted according to ``spec``."""
    new = [s.copy() for s in plan]
    if spec.pickup_merge:
        if new[spec.pickup_index].floor != src:
            raise ValueError("pickup merge into a stop on another floor")
        new[spec.pickup_index].pickups.append(pid)
    else:
        new.insert(spec.pickup_index, Stop(src, [pid], []))
    if spec.dropoff_index <= spec.pickup_index:
        raise ValueError("dropoff must come after pickup")
    if spec.dropoff_merge:
        if new[spec.dropoff_index].floor != dst:
            raise ValueError("dropoff merge into a stop on another floor")
        new[spec.dropoff_index].dropoffs.append(pid)
    else:
        new.insert(spec.dropoff_index, Stop(dst, [], [pid]))
    return new


def car_letter(car_id: int) -> str:
    return chr(ord("A") + car_id)
