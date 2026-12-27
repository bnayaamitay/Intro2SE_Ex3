"""Keeping the digital twin in line with the ``ElevatorState`` reports of the real cars.

Every report is evidence of where a car *is* and which stops it still has.  Car motion is
deterministic and only dwell times are random, so ``reconcile`` re-times the twin at the moments
that close a dwell and re-orders its stops to the reported ``queue``.  ``TwinSync`` adds what a
single report cannot tell: reports that are late or lost, cars that fell silent, and whether the
building parks its idle cars at all.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..contract import ElevatorState
from ..model import CarPhase, Passenger, PassengerState, Stop

if TYPE_CHECKING:
    from ..elevator import Elevator
    from ..simulator import Simulation

INF = math.inf
LastReport = tuple[int, int | None]         # (floor, first queued floor) of the previous report


@dataclass
class _Contact:
    """What is known about the reports of one car."""
    last: LastReport | None = None
    report_time: float = -1.0
    assign_time: float = -1.0
    missed: int = 0                         # expected reports in a row that did not come
    missed_since: float = 0.0
    skip_until: float | None = None         # silent: gets no calls before this time
    probes: int = 0                         # calls given to the silent car, without an answer


MAX_STOPS = 320      # stops of all cars together (the size of the board's table)


def free_stops(twin: "Simulation") -> int:
    """Stops the board's table could still take."""
    return MAX_STOPS - sum(len(car.plan) for car in twin.elevators)


class TwinSync:
    """Applies reports to the twin and watches for cars that stop reporting."""

    NEAR_FLOORS = 1.5           # the twin is right about a car's place if it is at most this far off
    MIN_MISSED = 3              # a silent car missed at least this many reports in a row ...
    QUIET_S = 20.0              # ... for longer than this ...
    CHANCE = 0.01               # ... which losing reports at the usual rate explains with less than this chance
    PAUSE_S = 60.0              # a silent car is skipped this long, doubled after every probe ...
    MAX_DOUBLINGS = 5           # ... up to 32 times
    MAX_VOTES = 3

    def __init__(self, twin: "Simulation"):
        self.twin = twin
        self.contacts = [_Contact() for _ in twin.elevators]
        self.parking_votes = 1              # evidence that the building parks idle cars (> 0: it does)
        self.expected = self.received = 0
        twin.expect_report = self._expect

    # ------------------------------------------------------ silent cars
    def _expect(self, car: int, now: float) -> None:
        contact = self.contacts[car]
        if contact.missed == 0:
            contact.missed_since = now
        contact.missed += 1

    def silent(self) -> tuple[int, ...]:
        """Cars to skip because they stopped reporting (out of service?).

        After the pause a car may get one call as a probe.  Any report ends its silence.  A building
        that never reports at all has no silent cars."""
        if not self.received:
            return ()
        now, limit = self.twin.now, self._missed_limit()
        out = []
        for i, contact in enumerate(self.contacts):
            if contact.missed >= limit and now - contact.missed_since > self.QUIET_S:
                if contact.skip_until is None:
                    self._pause(contact)
                if now < contact.skip_until:
                    out.append(i)
        return tuple(out)

    def _missed_limit(self) -> int:
        loss = 1.0 - self.received / self.expected
        limit, chance = self.MIN_MISSED, loss * loss * loss
        while chance > self.CHANCE and limit < 40:
            chance *= loss
            limit += 1
        return limit

    def _pause(self, contact: _Contact) -> None:
        contact.skip_until = self.twin.now + self.PAUSE_S * 2 ** min(contact.probes, self.MAX_DOUBLINGS)

    def chosen(self, car: int) -> None:
        """``car`` was given a call: older reports do not know about it."""
        contact = self.contacts[car]
        contact.assign_time = self.twin.now
        if contact.skip_until is not None:
            contact.probes += 1
            self._pause(contact)

    # ---------------------------------------------------------- reports
    def report(self, car: int, st: ElevatorState) -> bool:
        """Bring twin car ``car`` in line with a real report. Returns True if anything was corrected."""
        twin, contact, real = self.twin, self.contacts[car], self.twin.elevators[car]
        if st.time_s < max(contact.report_time, contact.assign_time):
            return False                    # delivered late: something newer is already known
        twin.advance_to(st.time_s)
        last, contact.last = contact.last, (st.floor, st.queue[0] if st.queue else None)
        contact.report_time = st.time_s
        self.expected += max(1, contact.missed)
        self.received += 1
        contact.missed, contact.skip_until, contact.probes = 0, None, 0
        if not st.queue:
            return self._no_stops(real, st, last)
        if last == (st.floor, None) and not self._near(real, st.floor):
            self._vote(-1)                  # it stayed idle here, but the twin had parked it elsewhere
        changed = reconcile(twin, car, st, last)
        return self._relocate(real, st.floor) or changed

    def _near(self, car: "Elevator", floor: int) -> bool:
        return abs(car.position(self.twin.now)[0] - floor) <= self.NEAR_FLOORS

    def _vote(self, vote: int) -> None:
        self.parking_votes = max(-self.MAX_VOTES, min(self.MAX_VOTES, self.parking_votes + vote))
        self.twin.auto_park = self.parking_votes > 0

    def _no_stops(self, car: "Elevator", st: ElevatorState, last: LastReport | None) -> bool:
        """The real car has no stops: it finished its last one, leaves to park, or arrived there."""
        twin, now = self.twin, self.twin.now
        parks = car.park_delay is not None
        changed = reconcile(twin, car.car_id, st, last) if car.plan or car.in_door_phase else False
        if car.phase == CarPhase.MOVING and car.park_target is not None and car.profile_start == now \
                and abs(car.profile.x0 - st.floor) <= self.NEAR_FLOORS:
            return changed                  # the twin sent it off at this very moment, too
        rests_here = car.phase == CarPhase.IDLE and car.floor == st.floor
        if last is not None and last[1] is not None:            # finished its last stop
            if not rests_here:
                _rest_at(car, st.floor, now)
            if parks and twin.auto_park:
                car.park_check_at = now + car.park_delay
            return changed or not rests_here
        if last is None or st.floor != last[0]:                 # first report, or arrived
            if last is not None:
                self._vote(1)
            if not rests_here:
                _rest_at(car, st.floor, now)
            return changed or not rests_here
        if rests_here and car.phase_start == now:
            return changed                  # the twin came to rest here at this very moment, too
        if not rests_here:                                      # same floor again: it leaves now ...
            if not self._near(car, st.floor):
                self._vote(-1)                                  # ... or never left
            _rest_at(car, st.floor, now)
        parked = parks and twin.auto_park and twin.try_park(car)
        return parked or changed or not rests_here

    def _relocate(self, car: "Elevator", floor: int) -> bool:
        """Restart a car with stops from the reported ``floor`` if the twin has it somewhere else."""
        now = self.twin.now
        if not car.plan:
            return False
        if car.phase == CarPhase.MOVING:
            if self._near(car, floor):
                return False
        elif car.phase != CarPhase.IDLE:
            if car.floor == floor:
                return False
            _finish_stop(self.twin, car, now)
            if not car.plan:
                return True
        stops = car.plan
        _rest_at(car, floor, now)
        car.plan = stops
        car._depart_or_open(now)
        return True


def reconcile(tw: "Simulation", i: int, st: ElevatorState, last: LastReport | None) -> bool:
    """Bring twin car ``i`` in line with a real report. Returns True if anything changed.

    The twin is re-timed at the moments that close a dwell - the *departure* from a stop
    and the car becoming *idle* - and its stop list is re-ordered to the reported ``queue``
    (which also handles buildings that order stops differently).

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
            car._set_phase(CarPhase.IDLE, now, INF)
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
        _sanitize(tw, car)
    return changed


def _finish_stop(tw: "Simulation", car: "Elevator", now: float) -> None:
    """The real car already left: complete the twin's current stop immediately."""
    if car.phase == CarPhase.DOOR_OPENING and car.plan:
        car._exchange(car.plan[0], now, tw)
    if car.plan and car.plan[0].floor == car.floor and not (car.plan[0].pickups or car.plan[0].dropoffs):
        car.plan.pop(0)
    car._current_stop = None
    car._set_phase(CarPhase.IDLE, now, INF)
    car.park_check_at = now + car.park_delay if (car.park_delay is not None and not car.plan) else None


def _rest_at(car: "Elevator", floor: int, now: float) -> None:
    """Put the twin car at rest on ``floor``, without stops."""
    car.plan = []
    car.profile = None
    car.floor = floor
    car.park_target = None
    car.park_check_at = None
    car._current_stop = None
    car._set_phase(CarPhase.IDLE, now, INF)


def _reorder(tw: "Simulation", car: "Elevator", queue: list[int]) -> bool:
    """Make the twin's stops equal the reported queue and attach the car's passengers to them again."""
    if [s.floor for s in car.plan] == queue:
        return False
    if car.in_door_phase and queue[:1] != [car.plan[0].floor]:
        car._current_stop = None                    # the stop being served is over in reality
        car._set_phase(CarPhase.IDLE, tw.now, INF)
    exchanged = car.phase in (CarPhase.DWELL, CarPhase.DOOR_CLOSING)      # nobody else moves at stop 0
    car.plan = [Stop(f) for f in queue]
    for pid in sorted(tw.passengers):
        p = tw.passengers[pid]
        if p.car_id == car.car_id and p.state in (PassengerState.WAITING, PassengerState.RIDING):
            _attach(car, p, 1 if exchanged else 0, tw.now)
    return True


def _attach(car: "Elevator", p: Passenger, first: int, now: float) -> None:
    """Find the stops of one passenger from stop ``first`` on.

    Waiting: the first stop at ``src`` that has a later stop at the target.  Without one the pickup
    is over, so they ride to the first stop at the target.  Without that they have arrived."""
    stops = car.plan
    if p.state == PassengerState.WAITING:
        for a in range(first, len(stops)):
            if stops[a].floor == p.src:
                b = next((b for b in range(a + 1, len(stops)) if stops[b].floor == p.target), None)
                if b is not None:
                    stops[a].pickups.append(p.pid)
                    stops[b].dropoffs.append(p.pid)
                    return
        p.state, p.board_time = PassengerState.RIDING, now
        car.onboard[p.pid] = p
    b = next((b for b in range(first, len(stops)) if stops[b].floor == p.target), None)
    if b is not None:
        stops[b].dropoffs.append(p.pid)
    else:
        car.onboard.pop(p.pid, None)
        p.state, p.arrival_time = PassengerState.DELIVERED, now


def _sanitize(tw: "Simulation", car: "Elevator") -> None:
    """Keep the twin plan valid for the planner after a correction."""
    seen: set[int] = set(car.onboard)
    for s in car.plan:
        s.pickups[:] = [pid for pid in s.pickups
                        if tw.passengers[pid].state == PassengerState.WAITING and pid not in seen]
        seen.update(s.pickups)
        s.dropoffs[:] = [pid for pid in s.dropoffs if pid in seen]
        seen.difference_update(s.dropoffs)
    for pid in sorted(seen):                # riders without a drop-off: add one at the end
        f = tw.passengers[pid].target
        if car.plan and car.plan[-1].floor == f:
            car.plan[-1].dropoffs.append(pid)
        elif free_stops(tw) > 0:
            car.plan.append(Stop(f, [], [pid]))
    for s in car.plan:                      # canonical order (the C++ twin iterates by pid)
        s.pickups.sort()
        s.dropoffs.sort()
