"""The fast insertion search against the brute force, and its limits (safe capacity, long plans)."""

import random
from dataclasses import replace

import pytest

from elevator_sim.dispatch import planner
from elevator_sim.dispatch.planner import (
    MODE_MARGINAL,
    MODE_SELFISH,
    MODE_WAIT_ONLY,
    PICKUP_POSITIONS,
    PlannerParams,
    best_insertion,
    brute_force_insertion,
    evaluate,
    plan_end_time,
    to_internal,
)
from elevator_sim.model import CarPhase, CarSnapshot, PassengerView, Stop

from .conftest import building, elevator, make_cfg

NOW = 500.0
DOORS = (CarPhase.DOOR_OPENING, CarPhase.DWELL, CarPhase.DOOR_CLOSING)


def random_params(rng: random.Random) -> PlannerParams:
    return PlannerParams(
        floor_height=1.0, vmax=rng.uniform(0.4, 2.2), accel=rng.uniform(0.2, 0.6),
        t_open=rng.uniform(1.0, 3.0), t_close=rng.uniform(1.0, 3.5), t_board=rng.uniform(0.5, 2.0),
        t_alight=rng.uniform(0.5, 2.0), min_dwell=rng.choice([0.0, 2.0]), capacity=rng.randint(1, 8),
        w_wait=rng.choice([1.0, 1.5]), w_ride=rng.choice([1.0, 0.6]), fair_threshold=rng.choice([0.0, 30.0, 60.0]),
        fair_weight=rng.choice([0.0, 0.05, 0.3]), monotone=False)


def random_world(rng: random.Random, riders: int, waiting: int, top: int = 12):
    """A car somewhere in its cycle with a valid plan, and a new passenger."""
    phase = rng.choice(list(CarPhase))
    pax: dict[int, PassengerView] = {}
    stops: list[Stop] = []

    def join(floor: int, first: int) -> int:
        """Index of a stop at ``floor`` (existing or new) from ``first`` on."""
        same = [k for k in range(first, len(stops)) if stops[k].floor == floor]
        if same:
            return rng.choice(same)
        k = rng.randint(first, len(stops))
        stops.insert(k, Stop(floor))
        return k

    if phase in DOORS:
        stops.append(Stop(rng.randint(0, top)))
    # people are not exchanged any more once the doors have opened
    first = 1 if phase in (CarPhase.DWELL, CarPhase.DOOR_CLOSING) else 0
    for pid in range(riders + waiting):
        src, dst = rng.sample(range(top + 1), 2)
        called = NOW - rng.uniform(0.0, 120.0)
        boarded = rng.uniform(called, NOW) if pid < riders else None
        pax[pid] = PassengerView(pid, called, src, dst, boarded)
        start = first
        if boarded is None:
            # keep the order of the stops that are already there: insert the pickup, then a later drop-off
            pickup = join(src, first)
            stops[pickup].pickups.append(pid)
            start = pickup + 1
        stops[join(dst, start)].dropoffs.append(pid)
    begun = NOW - rng.uniform(0.0, 1.0)
    at_door = phase in DOORS
    floor = stops[0].floor if at_door else rng.randint(0, top)
    moving = phase == CarPhase.MOVING
    x, v = (rng.uniform(0.0, top), rng.uniform(-0.4, 0.4)) if moving else (float(floor), 0.0)
    car = CarSnapshot(0, phase, floor, x, v, begun, NOW + rng.uniform(0.0, 2.0), tuple(range(riders)), tuple(stops))
    src, dst = rng.sample(range(top + 1), 2)
    pid = riders + waiting
    new = PassengerView(pid, NOW, src, dst, None)
    pax[pid] = new
    return car, to_internal(stops), new, pax


def assert_same(car, plan, new, pax, prm, mode, mu):
    fast = best_insertion(car, plan, new, pax, prm, NOW, mode, mu)
    brute = brute_force_insertion(car, plan, new, pax, prm, NOW, mode, mu)
    assert fast is not None and brute is not None           # riding alone at the end is always possible
    assert fast.spec == brute.spec
    for name in ("score", "marginal_cost", "predicted_board", "predicted_arrival"):
        assert getattr(fast, name) == pytest.approx(getattr(brute, name), rel=0, abs=1e-9)
    return fast


@pytest.mark.parametrize("part", range(4))
def test_fast_search_equals_brute_force_on_random_worlds(part):
    rng = random.Random(part)
    lengths, used = set(), set()
    for _ in range(2500):                                   # 10,000 worlds in total
        car, plan, new, pax = random_world(rng, rng.randint(0, 4), rng.randint(0, 4))
        mode = rng.choice([MODE_MARGINAL, MODE_MARGINAL, MODE_SELFISH, MODE_WAIT_ONLY])
        result = assert_same(car, plan, new, pax, random_params(rng), mode, rng.choice([0.0, 0.1, 0.7]))
        lengths.add(len(plan))
        used.add((result.spec.pickup_merge, result.spec.dropoff_merge, car.phase))
    assert {0, 1, 5, 9} <= lengths
    assert len(used) == 4 * len(CarPhase)                   # every kind of insertion in every phase


def test_fast_search_equals_brute_force_on_long_plans():
    """More than 24 stops: only the last positions may take the pickup, in both searches."""
    rng = random.Random(5)
    for _ in range(12):
        car, plan, new, pax = random_world(rng, 3, 22, top=40)
        assert len(plan) > PICKUP_POSITIONS + 1
        result = assert_same(car, plan, new, pax, replace(random_params(rng), capacity=30), MODE_MARGINAL, 0.3)
        assert result.spec.pickup_index > len(plan) - PICKUP_POSITIONS


def test_pickup_window_is_what_keeps_a_new_passenger_out_of_the_front(monkeypatch):
    floors = [f for k in range(15) for f in (2 * k + 1, 0)]
    pax = {pid: PassengerView(pid, NOW, 2 * pid + 1, 0, None) for pid in range(15)}
    plan = [(f, (k // 2,) if k % 2 == 0 else (), (k // 2,) if k % 2 else ()) for k, f in enumerate(floors)]
    car = CarSnapshot(0, CarPhase.IDLE, 0, 0.0, 0.0, 0.0, 0.0, (), ())
    new = PassengerView(99, NOW, 0, 1, None)
    prm = PlannerParams(1.0, 1.0, 0.5, 2.0, 2.0, 1.0, 1.0, 0.0, 8, monotone=False)
    pax[99] = new
    assert best_insertion(car, plan, new, pax, prm, NOW).spec.pickup_index == len(plan) - PICKUP_POSITIONS + 1
    monkeypatch.setattr(planner, "PICKUP_POSITIONS", 1000)
    assert best_insertion(car, plan, new, pax, prm, NOW).spec.pickup_index == 0


def test_plan_end_time_is_the_simulated_end():
    rng = random.Random(9)
    for _ in range(500):
        car, plan, _, pax = random_world(rng, rng.randint(0, 3), rng.randint(0, 4))
        prm = random_params(rng)
        expected = evaluate(car, plan, pax, prm, NOW, check_capacity=False).end_time
        assert plan_end_time(car, plan, prm, NOW) == pytest.approx(expected, rel=0, abs=1e-9)


def test_monotone_rides_never_reverse():
    """With ``monotone_ride`` nobody is carried away from their target."""
    cfg = make_cfg()
    cfg = cfg.with_overrides(dispatcher=replace(cfg.dispatcher,
                                                constraints=replace(cfg.dispatcher.constraints, monotone_ride=True)))
    prm = PlannerParams.from_config(cfg, 0)
    car = CarSnapshot(0, CarPhase.IDLE, 5, 5.0, 0.0, 0.0, 0.0, (), ())
    pax = {0: PassengerView(0, NOW, 5, 9, None), 1: PassengerView(1, NOW, 8, 2, None)}
    plan = [(5, (0,), ()), (9, (), (0,))]
    result = best_insertion(car, plan, pax[1], pax, prm, NOW)
    assert (result.spec.pickup_index, result.spec.dropoff_index) == (2, 3)      # after the ride up


def test_full_car_still_answers_and_never_plans_an_overload():
    """Capacity 1: the new ride may not overlap another one, so it goes to the end of the plan."""
    pax = {0: PassengerView(0, NOW, 0, 9, NOW), 1: PassengerView(1, NOW, 4, 6, None)}
    car = CarSnapshot(0, CarPhase.IDLE, 0, 0.0, 0.0, 0.0, 0.0, (0,), ())
    prm = PlannerParams(1.0, 1.0, 0.5, 2.0, 2.0, 1.0, 1.0, 0.0, 1, monotone=False)
    alone = best_insertion(car, [(9, (), (0,))], pax[1], pax, prm, NOW)
    assert (alone.spec.pickup_index, alone.spec.dropoff_index) == (1, 2)
    shared = best_insertion(car, [(9, (), (0,))], pax[1], pax, replace(prm, capacity=2), NOW)
    assert (shared.spec.pickup_index, shared.spec.dropoff_index) == (0, 1)


@pytest.mark.parametrize("persons, weight, expected", [
    (13, 1000, 12),         # 13 people of 75 kg are 975 kg on average: too close to the limit
    (8, 1000, 8),           # limited by the number of persons
    (13, 1250, 13),
    (5, 150, 1),
    (3, 60, 1),             # a car always takes one person
])
def test_safe_capacity_leaves_room_for_heavy_people(persons, weight, expected):
    cfg = make_cfg(building(elevators=[elevator("A", persons=persons, weight=weight)]))
    assert cfg.safe_capacity(cfg.elevators[0]) == expected
    assert PlannerParams.from_config(cfg, 0).capacity == expected
    assert expected <= cfg.capacity(cfg.elevators[0])
