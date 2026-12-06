"""Allocation core: insertion search, constraints, and prediction exactness."""

from dataclasses import replace

import pytest

from elevator_sim.dispatch import create_dispatcher
from elevator_sim.dispatch.planner import (MODE_MARGINAL, PlannerParams, best_insertion, evaluate,
                                           to_internal)
from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.model import InsertionSpec, PassengerState, PassengerView, Stop, apply_insertion
from elevator_sim.simulator import Simulation

from .conftest import make_cfg, run_sim


def cars_at(floors, **kw):
    cfg = make_cfg(enabled=False, **kw)
    e = replace(cfg.elevators, count=len(floors), initial_floors=tuple(floors))
    return cfg.with_overrides(elevators=e)


def test_nearest_idle_car_is_chosen():
    cfg = cars_at([0, 10, 19])
    _, res = run_sim(cfg, [(0.0, 9, 2)])
    assert res.passengers[0].car_id == 1


def test_same_origin_same_time_grouped_into_one_car():
    cfg = cars_at([0, 0, 0, 0])
    _, res = run_sim(cfg, [(0.0, 0, 12), (0.5, 0, 12), (1.0, 0, 13)])
    cars = {p.car_id for p in res.passengers}
    assert len(cars) == 1   # destination dispatch groups them


def test_apply_insertion_and_validation():
    plan = [Stop(3, [1], []), Stop(7, [], [1])]
    new = apply_insertion(plan, 2, 3, 9, InsertionSpec(0, True, 2, False))
    assert [s.floor for s in new] == [3, 7, 9] and new[0].pickups == [1, 2] and new[2].dropoffs == [2]
    assert plan[0].pickups == [1]            # original untouched
    with pytest.raises(ValueError):
        apply_insertion(plan, 2, 4, 9, InsertionSpec(0, True, 2, False))
    with pytest.raises(ValueError):
        apply_insertion(plan, 2, 3, 9, InsertionSpec(1, False, 1, False))


def test_capacity_constraint_in_evaluation():
    cfg = cars_at([0])
    prm = replace(PlannerParams.from_config(cfg), capacity=1)
    sim = Simulation(cfg, create_dispatcher(cfg))
    car = sim.view().cars[0]
    pax = {1: PassengerView(1, 0.0, 0, 5, None), 2: PassengerView(2, 0.0, 0, 6, None)}
    both = [(0, (1, 2), ()), (5, (), (1,)), (6, (), (2,))]
    assert not evaluate(car, both, pax, prm, 0.0).feasible
    seq = [(0, (1,), ()), (5, (), (1,)), (0, (2,), ()), (6, (), (2,))]
    assert evaluate(car, seq, pax, prm, 0.0).feasible


def test_monotone_constraint_forbids_wrong_direction_ride():
    cfg = cars_at([0], monotone_ride=True)
    prm = PlannerParams.from_config(cfg)
    sim = Simulation(cfg, create_dispatcher(cfg))
    car = sim.view().cars[0]
    pax = {1: PassengerView(1, 0.0, 0, 10, None), 2: PassengerView(2, 0.0, 5, 1, None)}
    plan = [(0, (1,), ()), (10, (), (1,))]
    res = best_insertion(car, plan, pax[2], pax, prm, 0.0, MODE_MARGINAL)
    new = apply_insertion([Stop(f, list(p), list(d)) for f, p, d in plan], 2, 5, 1, res.spec)
    floors = [s.floor for s in new]
    assert floors.index(5) > floors.index(10)     # picked up only after the up-rider left
    bad = [(0, (1,), ()), (5, (2,), ()), (10, (), (1,)), (1, (), (2,))]
    assert not evaluate(car, bad, pax, prm, 0.0).feasible
    relaxed = replace(prm, monotone=False)
    assert evaluate(car, bad, pax, relaxed, 0.0).feasible


def test_malformed_plan_is_infeasible():
    cfg = cars_at([0])
    prm = PlannerParams.from_config(cfg)
    car = Simulation(cfg, create_dispatcher(cfg)).view().cars[0]
    pax = {1: PassengerView(1, 0.0, 0, 5, None)}
    assert not evaluate(car, [(0, (1,), ())], pax, prm, 0.0).feasible   # never dropped off


def test_park_stops_are_ignored_by_planner():
    assert to_internal([Stop(3, park=True), Stop(4, [1], [])]) == [(4, (1,), ())]


@pytest.mark.parametrize("preset", ["full_day", "heavy"])
@pytest.mark.parametrize("monotone", [False, True])
def test_predictions_exact_when_no_new_calls(preset, monotone):
    """After the last call, every predicted arrival equals the simulated one (no obstruction)."""
    cfg = with_preset(make_cfg(enabled=False, monotone_ride=monotone), preset, 900, seed=3)
    reqs = RequestGenerator(cfg).generate()
    d = create_dispatcher(cfg)
    sim = Simulation(cfg, d, reqs)
    sim.advance_to(reqs[-1].time)
    view = sim.view()
    prm = PlannerParams.from_config(cfg)
    predicted = {}
    for car in view.cars:
        plan = to_internal(car.plan)
        for pid in [*car.onboard, *[q for s in plan for q in s[1]]]:
            ev = evaluate(car, plan, view.passengers, prm, view.now, target_pid=pid)
            assert ev.feasible
            predicted[pid] = ev.target_arrival
    res = sim.run()
    assert res.completed and predicted
    for p in res.passengers:
        if p.pid in predicted:
            assert p.arrival_time == pytest.approx(predicted[p.pid], abs=1e-6)


def test_every_delivered_passenger_rode_assigned_car(cfg_no_park):
    reqs = RequestGenerator(cfg_no_park).generate(0, 900)
    sim, res = run_sim(cfg_no_park, reqs)
    by_stop = {}
    for s in res.stops:
        for pid in s.boarded:
            by_stop.setdefault(pid, []).append(("b", s.car_id, s.floor))
        for pid in s.alighted:
            by_stop.setdefault(pid, []).append(("a", s.car_id, s.floor))
    for p in res.passengers:
        assert p.state == PassengerState.DELIVERED
        assert by_stop[p.pid] == [("b", p.car_id, p.src), ("a", p.car_id, p.target)]
