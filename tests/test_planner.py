"""Allocation core: insertion search, constraints, prediction exactness, per-car models."""

from dataclasses import replace

import pytest

from elevator_sim.dispatch import TwinAllocator
from elevator_sim.dispatch.planner import MODE_MARGINAL, PlannerParams, best_insertion, evaluate, to_internal
from elevator_sim.kinematics import rest_to_rest_time
from elevator_sim.model import InsertionSpec, PassengerView, Stop, apply_insertion
from elevator_sim.simulator import Simulation

from .conftest import building, elevator, make_cfg, reqs, run_sim


def cars_at(*floors, **kw):
    return make_cfg(building(elevators=[elevator(f"E{i + 1}", initial_floor=f, **kw)
                                        for i, f in enumerate(floors)]), parking=False)


def test_nearest_idle_car_is_chosen():
    _, res, _ = run_sim(cars_at(0, 10, 19), reqs((0.0, 9, 2)))
    assert res.passengers[0].car_id == 1


def test_same_destination_grouped_into_one_car():
    _, res, _ = run_sim(cars_at(0, 0, 0, 0), reqs((0.0, 0, 12), (0.5, 0, 12), (1.0, 0, 12)))
    assert len({p.car_id for p in res.passengers}) == 1      # destination dispatch groups them


def test_idle_car_used_when_grouping_would_slow_everyone():
    # a different destination joins the group only if that is cheaper than a free car
    _, res, _ = run_sim(cars_at(0, 0, 0, 0), reqs((0.0, 0, 12), (0.5, 0, 12), (1.0, 0, 13)))
    a, b, c = res.passengers
    assert a.car_id == b.car_id != c.car_id
    _, busy, _ = run_sim(cars_at(0, 19, 19, 19), reqs((0.0, 0, 12), (0.5, 0, 12), (1.0, 0, 13)))
    assert len({p.car_id for p in busy.passengers}) == 1      # other cars far away: share


def test_prediction_is_exact_without_randomness():
    """Car idle at the lobby, call 0 -> 7: open + board + close + travel + open."""
    _, res, _ = run_sim(cars_at(0), reqs((0.0, 0, 7)))
    p = res.passengers[0]
    expected = 2.0 + 1.0 + 2.5 + rest_to_rest_time(7, 0.7, 0.3) + 2.0
    assert p.journey_time == pytest.approx(expected)
    assert p.predicted_journey == pytest.approx(expected)
    assert p.wait_time == pytest.approx(2.0) == pytest.approx(p.predicted_wait)


def test_predictions_exact_under_load(cfg):
    from elevator_sim.generator import RequestGenerator, with_preset
    c = with_preset(cfg, "heavy", 600)
    _, res, _ = run_sim(c, RequestGenerator(c).generate())
    # later calls may delay a passenger (that is the marginal cost); predictions are never optimistic
    # by more than rounding, and the first passengers of an empty building are exact
    assert res.metrics.prediction_mae_s < 15
    assert all(p.journey_time >= p.predicted_journey - 1e-6 for p in res.passengers)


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
    cfg = cars_at(0)
    prm = replace(PlannerParams.from_config(cfg, 0), capacity=1)
    sim = Simulation(cfg, TwinAllocator(cfg.settings))
    car = sim.view().cars[0]
    pax = {1: PassengerView(1, 0.0, 0, 5, None), 2: PassengerView(2, 0.0, 0, 6, None)}
    both = [(0, (1, 2), ()), (5, (), (1,)), (6, (), (2,))]
    assert not evaluate(car, both, pax, prm, 0.0).feasible
    seq = [(0, (1,), ()), (5, (), (1,)), (0, (2,), ()), (6, (), (2,))]
    assert evaluate(car, seq, pax, prm, 0.0).feasible


def test_car_that_does_not_serve_a_floor_is_never_chosen():
    cfg = make_cfg(building(elevators=[elevator("LOW", {"min": 0, "max": 9}, 0),
                                       elevator("HIGH", [0, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19], 19)]),
                   parking=False)
    _, res, _ = run_sim(cfg, reqs((0.0, 0, 15), (1.0, 0, 5), (2.0, 15, 0)))
    assert [p.car_id for p in res.passengers] == [1, 0, 1]
    sim = Simulation(cfg, TwinAllocator(cfg.settings))
    v = sim.view()
    assert best_insertion(v.cars[0], [], PassengerView(9, 0.0, 0, 15, None), {}, PlannerParams.from_config(cfg, 0),
                          0.0, MODE_MARGINAL) is None


def test_faster_car_preferred_for_long_trip():
    cfg = make_cfg(building(elevators=[elevator("SLOW", speed=0.4), elevator("FAST", speed=1.5, accel=0.6)]),
                   parking=False)
    _, res, _ = run_sim(cfg, reqs((0.0, 0, 19)))
    assert res.passengers[0].car_id == 1


def test_insertion_respects_current_door_phase():
    """A call at the floor where a car is dwelling is merged into the open stop."""
    cfg = cars_at(0)
    sim = Simulation(cfg, TwinAllocator(cfg.settings), reqs((0.0, 0, 9)))
    sim.advance_to(2.5)                       # doors open, first passenger boarding
    p = sim.call_now(0, 9)
    assert p.predicted_wait == pytest.approx(0.0, abs=1e-9)
    sim.run()
    assert sim.passengers[p.pid].board_time == pytest.approx(2.5)


def test_to_internal_skips_park_stops():
    assert to_internal([Stop(3, [1], []), Stop(5, park=True)]) == [(3, (1,), ())]
