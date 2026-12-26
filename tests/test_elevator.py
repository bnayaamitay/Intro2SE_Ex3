"""Car behaviour: contract reports, door cycle, served floors, capacity / left behind."""

from dataclasses import replace

import pytest

from elevator_sim.contract import ElevatorState
from elevator_sim.dispatch import TwinAllocator
from elevator_sim.model import CarPhase, PassengerState
from elevator_sim.simulator import Simulation

from .conftest import building, elevator, make_cfg, reqs, run_sim


class Spy(TwinAllocator):
    """Real allocator that also records every contract message it receives."""

    def __init__(self, settings):
        super().__init__(settings)
        self.states: list[ElevatorState] = []
        self.requests = []

    def on_request(self, req):
        self.requests.append(req)
        return super().on_request(req)

    def on_state(self, state):
        self.states.append(state)
        super().on_state(state)


def single(**kw):
    return make_cfg(building(elevators=[elevator("E1", **kw)]), parking=False)


def test_reports_at_arrival_departure_and_idle():
    cfg = single()
    spy = Spy(cfg.settings)
    Simulation(cfg, spy, reqs((0.0, 0, 5))).run()
    seen = [(s.floor, s.queue) for s in spy.states]
    assert seen[0] == (0, (0, 5))                # right after the Response
    assert (0, (5,)) in seen                     # departure from the lobby
    assert (5, (5,)) in seen                     # arrival at 5
    assert seen[-1] == (5, ())                   # idle
    assert all(s.persons is not None and s.load_kg is not None for s in spy.states)
    times = [s.time_s for s in spy.states]
    assert times == sorted(times)


def test_floor_while_moving_is_last_floor_passed():
    cfg = single()
    sim = Simulation(cfg, Spy(cfg.settings), reqs((0.0, 0, 10)))
    car = sim.elevators[0]
    seen = set()
    while sim.step():
        x, v = car.position(sim.now)
        if car.phase == CarPhase.MOVING:
            for dt in (0.5, 1.0, 2.0, 4.0):
                xs, vs = car.position(sim.now + dt)
                if car.phase == CarPhase.MOVING and vs > 0:
                    assert car.last_floor(sim.now + dt) == int(xs + 1e-9)
                    seen.add(car.last_floor(sim.now + dt))
    assert seen


def test_door_cycle_and_dwell_from_boarding_time():
    cfg = single(door_open=1.5, door_close=3.0, mean=2.0)
    _, res, _ = run_sim(cfg, reqs((0.0, 0, 1)))
    from elevator_sim.kinematics import rest_to_rest_time
    s0, s1 = res.stops[0], res.stops[1]
    assert (s0.floor, s0.arrival_time, s1.floor) == (0, 0.0, 1)
    assert s1.arrival_time == pytest.approx(1.5 + 2.0 + 3.0 + rest_to_rest_time(1, 0.7, 0.3))
    assert res.passengers[0].arrival_time == pytest.approx(s1.arrival_time + 1.5)


def test_random_boarding_follows_contract_distribution():
    cfg = make_cfg(building(elevators=[elevator("E1", mean=1.2, std=0.4, minimum=0.5)]))
    sim = Simulation(cfg, TwinAllocator(cfg.settings), reqs(*[(i * 40.0, 0, 3) for i in range(60)]))
    res = sim.run()
    b = [p.board_s for p in res.passengers]
    assert min(b) >= 0.5 and len(set(b)) > 50
    assert sum(b) / len(b) == pytest.approx(1.2, abs=0.15)


def test_initial_floor_from_contract():
    cfg = make_cfg(building(elevators=[elevator("E1", initial_floor=7), elevator("E2", initial_floor=13)]),
                   parking=False)
    sim = Simulation(cfg, TwinAllocator(cfg.settings))
    assert [e.floor for e in sim.elevators] == [7, 13]
    assert sim.elevators[1].state(0.0) == ElevatorState("E2", 0.0, 13, (), 0, 0.0)


def test_full_car_leaves_people_who_call_again():
    """Heavier people than the planner assumed -> contract section 9 re-request.

    The planner keeps a margin for normal weight differences, so the weights here differ much more."""
    found = False
    for seed in range(30):
        b = building(elevators=[elevator("E1", weight=190, persons=5)], seed=seed)
        cfg = make_cfg(b, parking=False)
        cfg = cfg.with_overrides(passengers=replace(cfg.passengers, weight_stddev_kg=40.0))
        _, res, _ = run_sim(cfg, reqs((0.0, 0, 9), (0.0, 0, 9), (0.1, 0, 8)))
        left = [p for p in res.passengers if p.state == PassengerState.LEFT_BEHIND]
        if not left:
            continue
        found = True
        assert res.completed
        again = {p.request_id for p in res.passengers}
        for p in left:
            assert f"{p.request_id}.r" in again
        retry = [p for p in res.passengers if ".r" in p.request_id]
        assert all(p.first_request_time in (0.0, 0.1) for p in retry)
        assert all(p.state in (PassengerState.DELIVERED, PassengerState.LEFT_BEHIND) for p in res.passengers)
        delivered = {p.request_id.split(".")[0] for p in res.passengers if p.state == PassengerState.DELIVERED}
        assert delivered == {"R0001", "R0002", "R0003"}           # everybody arrives in the end
        break
    assert found, "no seed produced an overweight situation"


def test_car_only_stops_at_served_floors():
    cfg = make_cfg(building(elevators=[elevator("ODD", [0, 1, 3, 5, 7, 9]), elevator("ALL", {"min": 0, "max": 9})],
                            floors={"min": 0, "max": 9}))
    from elevator_sim.generator import RequestGenerator, with_preset
    c = with_preset(cfg, "interfloor", 900)
    _, res, _ = run_sim(c, RequestGenerator(c).generate())
    served = {0: {0, 1, 3, 5, 7, 9}, 1: set(range(10))}
    assert all(s.floor in served[s.car_id] for s in res.stops)
    assert res.completed
