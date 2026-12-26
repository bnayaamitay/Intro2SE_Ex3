"""Where cars without stops wait: the policy against a plain formula, and when it is asked."""

import random
from dataclasses import replace

import pytest

from elevator_sim.config import ConfigError
from elevator_sim.contract import Request
from elevator_sim.dispatch import TwinAllocator
from elevator_sim.dispatch.traffic import ParkingPolicy, TrafficAnalyzer
from elevator_sim.kinematics import rest_to_rest_time
from elevator_sim.model import CarPhase
from elevator_sim.simulator import MAX_REPARK, Simulation

from .conftest import building, elevator, make_cfg, reqs


def expected_response(cfg, demand, car, floor, others) -> float:
    """The design's formula in seconds: E[time until a car reaches the next call]."""
    p = cfg.dispatcher.parking.unavailable_prob

    def reach(j, start, busy_s, g):
        e = cfg.elevators[j]
        if g not in e.floors:
            return 200.0
        return 0.5 * busy_s + rest_to_rest_time(abs(start - g), e.max_speed, e.acceleration)

    total = 0.0
    for g, weight in demand.items():
        near = sorted(sorted(reach(j, x, s, g) for j, x, s in others)[:3] + [reach(car, floor, 0.0, g)])
        shares = [(1 - p) * p ** k for k in range(len(near) - 1)]
        total += weight * sum(c * t for c, t in zip([*shares, 1 - sum(shares)], near))
    return total / sum(demand.values())


def random_building(rng: random.Random):
    top = rng.randint(4, 16)
    cars = []
    for i in range(rng.randint(1, 6)):
        floors = sorted({0, *rng.sample(range(top + 1), rng.randint(3, top))}) if rng.random() < 0.4 \
            else {"min": 0, "max": top}
        cars.append(elevator(f"E{i}", floors, speed=rng.uniform(0.4, 2.0), accel=rng.uniform(0.2, 0.6)))
    cars[0]["floors"] = {"min": 0, "max": top}
    return make_cfg(building(elevators=cars, floors={"min": 0, "max": top}))


def test_choice_equals_the_formula_on_random_buildings():
    rng = random.Random(1)
    moved = stayed = 0
    for _ in range(400):
        cfg = random_building(rng)
        traffic = TrafficAnalyzer.from_config(cfg)
        for t in range(rng.randint(0, 40)):
            traffic.record(float(t), rng.choice(cfg.floors), 0)
        policy = ParkingPolicy(traffic, cfg)
        car = rng.randrange(len(cfg.elevators))
        here = rng.choice(cfg.elevators[car].floors)
        others = [(j, rng.choice(e.floors), rng.choice([0.0, rng.uniform(0.0, 60.0)]))
                  for j, e in enumerate(cfg.elevators) if j != car]
        demand = traffic.demand(40.0)
        value = {f: expected_response(cfg, demand, car, f, others) for f in {*cfg.elevators[car].floors, here}}
        choice = policy.choose(car, here, others, 40.0)
        rounding = 0.002                                    # the policy works in whole milliseconds
        if choice is None:
            stayed += 1
            assert min(value.values()) >= value[here] - 0.2 - rounding
        else:
            moved += 1
            assert choice in cfg.elevators[car].floors
            assert value[choice] <= min(value.values()) + rounding
            assert value[choice] < value[here] - 0.2 + rounding
    assert moved > 50 and stayed > 50


def test_shares_of_the_nearest_cars():
    for cars, shares in ((1, [1000]), (2, [700, 300]), (3, [700, 210, 90]), (4, [700, 210, 63, 27]),
                         (6, [700, 210, 63, 27])):
        cfg = make_cfg(building(elevators=[elevator(f"E{i}") for i in range(cars)]))
        assert ParkingPolicy(TrafficAnalyzer.from_config(cfg), cfg).shares == shares


def test_calls_per_minute_counts_from_the_first_call():
    t = TrafficAnalyzer(range(5), 0, window_s=600)
    assert t.calls_per_min(1000.0) == 0.0
    for i in range(6):
        t.record(1000.0 + i, 0, 3)                          # an allocator that started late (or rebooted)
    assert t.calls_per_min(1005.0) == pytest.approx(6.0)    # at least one minute is assumed
    assert t.calls_per_min(1120.0) == pytest.approx(3.0)
    assert t.calls_per_min(5000.0) == 0.0


def test_free_cars_are_reconsidered_after_every_assignment(cfg):
    """A car on its way to park changes its mind when a call takes another car away."""
    events = []
    sim = Simulation(cfg, TwinAllocator(cfg.settings))
    sim.listeners.append(events.append)
    sim.call_now(0, 9)
    parks = [e for e in events if e.kind == "park"]
    assert parks and all(e.time == 0.0 for e in parks)
    taken = next(e.car_id for e in events if e.kind == "request")
    assert taken not in {e.car_id for e in parks}
    moving = [c for c in sim.elevators if c.park_target is not None]
    assert moving and all(c.phase == CarPhase.MOVING and not c.plan for c in moving)
    sim.advance_to(3.0)
    before = {c.car_id: c.park_target for c in moving}
    for _ in range(12):                                     # the demand moves to the top floor
        sim.call_now(19, 0)
    after = {c.car_id: c.park_target for c in sim.elevators if c.park_target is not None}
    assert after and any(before.get(i) not in (None, f) for i, f in after.items())


def test_call_takes_over_a_car_on_its_way_to_park(cfg):
    sim = Simulation(cfg, TwinAllocator(cfg.settings), reqs((0.0, 0, 3)))
    sim.advance_to(4.0)
    car = next(c for c in sim.elevators if c.park_target is not None)
    x, v = car.position(4.0)
    assert v > 0
    p = sim.call_now(int(x) + 2, 0)
    assert p.car_id == car.car_id and car.park_target is None
    assert car.position(4.0) == (x, v)                      # it continues without a jump
    assert sim.run().completed


def test_at_most_eight_cars_are_reconsidered_per_call(monkeypatch):
    cfg = make_cfg(building(elevators=[elevator(f"E{i:02d}") for i in range(14)]))
    asked = []
    original = ParkingPolicy.choose
    monkeypatch.setattr(ParkingPolicy, "choose",
                        lambda self, car, *rest: (asked.append(car), original(self, car, *rest))[1])
    alloc = TwinAllocator(cfg.settings)
    alloc.configure(cfg.contract)
    winner = alloc.on_request(Request(0.0, "R1", 0, 9)).elevator_id
    assert MAX_REPARK == 8 and asked == [i for i in range(14) if f"E{i:02d}" != winner][:8]


def test_no_parking_means_no_moves():
    cfg = make_cfg(parking=False, std=0.0)
    events = []
    sim = Simulation(cfg, TwinAllocator(cfg.settings), reqs((0.0, 0, 3), (100.0, 7, 0)))
    sim.listeners.append(events.append)
    sim.run()
    assert not [e for e in events if e.kind == "park"]


@pytest.mark.parametrize("change", [{"unavailable_prob": 1.0}, {"unavailable_prob": -0.1}, {"busy_weight": -1.0},
                                    {"min_gain_s": -1.0}, {"uniform_prior_weight": -0.1}])
def test_bad_parking_settings_are_refused(cfg, change):
    d = cfg.dispatcher
    with pytest.raises(ConfigError):
        cfg.with_overrides(dispatcher=replace(d, parking=replace(d.parking, **change)))
