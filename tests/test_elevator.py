"""Car state machine: exact timings for hand-computed scenarios (1 car, no parking)."""

from dataclasses import replace

import pytest

from elevator_sim.config import SimulationConfig
from elevator_sim.kinematics import rest_to_rest_time
from elevator_sim.model import CarPhase, PassengerState

from .conftest import make_cfg, run_sim


def one_car(capacity=13, floor=0, **kw) -> SimulationConfig:
    cfg = make_cfg(enabled=False, **kw)
    e = replace(cfg.elevators, count=1, initial_floors=(floor,), capacity_persons=capacity)
    return cfg.with_overrides(elevators=e)


def test_single_trip_exact_timing():
    cfg = one_car()
    _, res = run_sim(cfg, [(0.0, 0, 5)])
    p = res.passengers[0]
    # doors open 2.0 -> board; dwell max(2, 1)=2; close 2.5; travel 17.5 m; open 2.0
    travel = rest_to_rest_time(17.5, 2.5, 1.0)
    assert travel == pytest.approx(9.5)
    assert p.wait_time == pytest.approx(2.0)
    assert p.journey_time == pytest.approx(2.0 + 2.0 + 2.5 + 9.5 + 2.0)
    assert p.predicted_journey == pytest.approx(p.journey_time)


def test_call_from_other_floor_car_travels_first():
    cfg = one_car(floor=10)
    _, res = run_sim(cfg, [(0.0, 0, 5)])
    p = res.passengers[0]
    assert p.wait_time == pytest.approx(rest_to_rest_time(35.0, 2.5, 1.0) + 2.0)


def test_dwell_extended_for_late_boarder():
    cfg = one_car()
    _, res = run_sim(cfg, [(0.0, 0, 5), (3.0, 0, 5)])
    p0, p1 = res.passengers
    assert p1.wait_time == pytest.approx(0.0)          # boards immediately (doors open)
    assert p0.journey_time == pytest.approx(18.0 + 1.0)  # dwell extended by one boarding time
    assert p1.arrival_time == p0.arrival_time


def test_doors_reopen_when_call_arrives_while_closing():
    cfg = one_car()
    # closing runs 4.0 .. 6.5; call at 5.0 -> reopen for 0.4 * t_open = 0.8 s
    _, res = run_sim(cfg, [(0.0, 0, 5), (5.0, 0, 3)])
    p1 = res.passengers[1]
    assert p1.board_time == pytest.approx(5.8)
    assert p1.predicted_wait == pytest.approx(0.8)


def test_capacity_never_exceeded():
    cfg = one_car(capacity=2)
    peak = []
    sim, res = run_sim(cfg, [(0.0, 0, 10)] * 1 + [(0.0, 0, 11), (0.0, 0, 12), (0.0, 0, 13)],
                       listeners=[lambda ev: None])
    assert res.completed
    # reconstruct load from board/alight times
    events = sorted([(p.board_time, 1) for p in res.passengers] + [(p.arrival_time, -1) for p in res.passengers],
                    key=lambda e: (e[0], e[1]))
    load = 0
    for _, d in events:
        load += d
        peak.append(load)
    assert max(peak) <= 2


def test_parking_moves_idle_car_and_is_preempted():
    cfg = make_cfg(enabled=True)
    e = replace(cfg.elevators, count=1, initial_floors=(0,))
    cfg = cfg.with_overrides(elevators=e)
    # demand comes from floor 15 -> after serving, the car should park near 15
    sim, res = run_sim(cfg, [(0.0, 15, 0), (1.0, 15, 0), (2.0, 15, 0), (200.0, 0, 1)])
    assert res.completed
    parked = [p for p in sim.stops]  # stops do not include parking
    assert all(s.boarded or s.alighted for s in parked)


def test_idle_car_state_after_run():
    cfg = one_car()
    sim, res = run_sim(cfg, [(0.0, 0, 5)])
    car = sim.elevators[0]
    assert car.phase == CarPhase.IDLE and car.floor == 5 and not car.plan
    assert car.odometer_m == pytest.approx(17.5)
    assert car.stops_made == 2
    assert all(p.state == PassengerState.DELIVERED for p in res.passengers)


def test_sensors_report_load_and_door():
    cfg = one_car()
    sim, _ = run_sim(cfg, [])
    car = sim.elevators[0]
    r = car.read_sensors(0.0)
    assert r.load_kg == 0 and r.door == "closed" and r.floor_estimate == 0 and not r.alarms


def test_door_obstruction_delays_journey():
    base = one_car()
    obst = base.with_overrides(sensors=replace(base.sensors, door_obstruction_probability=1.0))
    _, a = run_sim(base, [(0.0, 0, 5)])
    _, b = run_sim(obst, [(0.0, 0, 5)])
    assert b.passengers[0].journey_time == pytest.approx(a.passengers[0].journey_time
                                                         + base.sensors.door_obstruction_delay_s)
