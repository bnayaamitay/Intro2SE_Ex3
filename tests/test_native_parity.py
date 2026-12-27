"""The C++ core decides exactly like the Python twin: every answer, every value of ``SCORES``, every correction.

``Both`` stands between a simulated building and the two twins. It sends each contract message to the Python twin
and to the host build of the firmware core, and compares them after every single request.
"""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from elevator_sim.config import SimulationConfig
from elevator_sim.contract import ElevatorState, Request
from elevator_sim.dispatch import MODES, TwinAllocator, create_allocator
from elevator_sim.dispatch.allocator import MAX_LIVE, Allocator
from elevator_sim.dispatch.traffic import MAX_CALLS
from elevator_sim.generator import PRESETS
from elevator_sim.simulator import Simulation

from .conftest import building, elevator, make_cfg
from .test_twin_sync import FAULTS, FaultyLink, clinic, hotel, traffic

pytestmark = pytest.mark.native

CHALLENGE = Path(__file__).resolve().parents[1] / "challenge" / "four-elevators.config.json"
BUILDINGS = {"default": (make_cfg, 1.0), "challenge": (lambda: SimulationConfig.load(CHALLENGE), 1.0),
             "hotel": (hotel, 1.0), "clinic": (clinic, 0.4)}
VALUES = ("score", "marginal", "board", "arrival")


def printed(value):
    """A value as the board prints it (``SCORES`` has six decimals)."""
    return None if value is None else float(f"{value:.6f}")


class Both(Allocator):
    """The Python twin, checked against the C++ core message by message."""
    name = "both"

    def __init__(self, cfg, algorithm="mci"):
        self.python = TwinAllocator(cfg.settings, algorithm)
        self.board = create_allocator(cfg, algorithm, "subprocess")
        self.decisions = {}
        for source, allocator in (("python", self.python), ("board", self.board)):
            allocator.decision_sink = lambda d, source=source: self.decisions.update({source: d})
        self.answers = self.corrections = 0

    def configure(self, config):
        self.check_corrections()
        self.python.configure(config)
        self.board.configure(config)
        self.python.corrections = 0             # the board counts from its last configuration, too

    def on_request(self, req):
        response = self.python.on_request(req)
        assert self.board.on_request(req) == response, req
        ours, theirs = self.decisions["python"], self.decisions["board"]
        assert theirs.winner == ours.winner == response.elevator_id
        for a, b in zip(ours.cars, theirs.cars, strict=True):
            assert a.elevator_id == b.elevator_id
            assert [printed(getattr(a, v)) for v in VALUES] == [getattr(b, v) for v in VALUES], req
        self.answers += 1
        return response

    def on_state(self, state):
        self.python.on_state(state)
        self.board.on_state(state)

    def check_corrections(self):
        """Both twins were corrected by the same number of reports."""
        if self.answers:
            assert self.board.stats()["corrections"] == self.python.corrections
            self.corrections += self.python.corrections

    def close(self):
        self.board.close()


@pytest.fixture
def both(native_binary):
    made = []

    def make(cfg, algorithm="mci"):
        made.append(Both(cfg, algorithm))
        return made[-1]
    yield make
    for allocator in made:
        allocator.close()


def compare(allocator, cfg, requests, **fault):
    """Run the building with ``allocator`` behind a (faulty) link; every message is compared on the way."""
    result = Simulation(cfg, FaultyLink(allocator, **fault), requests).run()
    assert result.completed and allocator.answers >= len(requests) > 0
    allocator.check_corrections()
    return result


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("name", BUILDINGS)
def test_every_preset_in_every_building(both, name, preset):
    make, rate = BUILDINGS[name]
    cfg, requests = traffic(make(), preset, 2400, rate)
    allocator = both(cfg)
    compare(allocator, cfg, requests)
    assert allocator.corrections > 0            # random boarding times: the reports were needed


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", BUILDINGS)
def test_every_report_fault_in_every_building(both, name, fault):
    make, rate = BUILDINGS[name]
    for preset, seed in (("heavy", 11), ("full_day", 12)):
        cfg, requests = traffic(make(), preset, 1500, rate, seed)
        compare(both(cfg), cfg, requests, **FAULTS[fault])


@pytest.mark.parametrize("algorithm", sorted(MODES))
@pytest.mark.parametrize("name", BUILDINGS)
def test_every_algorithm(both, name, algorithm):
    make, rate = BUILDINGS[name]
    cfg, requests = traffic(make(), "lunch", 1500, rate)
    compare(both(cfg, algorithm), cfg, requests)


@pytest.mark.parametrize("mute", [lambda s: s.elevator_id == "E2" and 600 <= s.time_s < 2400,
                                  lambda s: s.time_s >= 300], ids=["one car", "all cars"])
def test_cars_out_of_contact(both, cfg_random, mute):
    cfg, requests = traffic(cfg_random, "heavy", 3000)
    compare(both(cfg), cfg, requests, mute=mute)


def test_building_that_never_parks(both, cfg_random):
    cfg, requests = traffic(cfg_random, "full_day", 3000)
    allocator = both(cfg)
    sim = Simulation(cfg, allocator, requests)
    sim.auto_park = False
    assert sim.run().completed
    assert not allocator.python.twin.auto_park
    allocator.check_corrections()


@pytest.mark.parametrize("name", BUILDINGS)
def test_monotone_rides(both, name):
    """The optional constraint takes the brute-force path in both languages."""
    make, rate = BUILDINGS[name]
    cfg = make()
    d = cfg.dispatcher
    cfg = cfg.with_overrides(dispatcher=replace(d, constraints=replace(d.constraints, monotone_ride=True)))
    cfg, requests = traffic(cfg, "lunch", 900, rate)
    compare(both(cfg), cfg, requests)


def test_overloaded_clinic(both):
    cfg, requests = traffic(clinic(), "heavy", 3600, 0.4 * 1.6)
    compare(both(cfg), cfg, requests)


# --------------------------------------------------------------- hard limits
def test_single_car_with_a_full_passenger_table(both):
    """One car collects 128 passengers and far more stops than any normal plan has."""
    cfg = make_cfg(building(floors={"min": 0, "max": 60}, elevators=[elevator("E1", {"min": 0, "max": 60})]))
    rng = random.Random(3)
    requests = [Request(0.5 * i, f"R{i:03d}", *rng.sample(cfg.floors, 2)) for i in range(MAX_LIVE + 30)]
    allocator = both(cfg)
    allocator.configure(cfg.contract)
    for request in requests:
        allocator.on_request(request)
    twin = allocator.python.twin
    assert twin.live_passengers() == MAX_LIVE and len(twin.elevators[0].plan) > 200


def test_more_live_passengers_than_the_table_holds(both, cfg_random):
    requests = [Request(0.1 * i, f"R{i:03d}", i % 3, 5 + i % 14) for i in range(MAX_LIVE + 40)]
    compare(both(cfg_random), cfg_random, requests)


def test_more_calls_than_the_demand_window_holds(both):
    cfg = make_cfg(building(floors={"min": 0, "max": 3}, elevators=[
        elevator(f"E{i:02d}", {"min": 0, "max": 3}, i % 4, speed=3.0, accel=2.0, door_open=0.5, door_close=0.5,
                 mean=0.3, minimum=0.1) for i in range(12)]))
    rng = random.Random(8)
    requests = [Request(0.7 * i, f"R{i:03d}", *rng.sample(cfg.floors, 2)) for i in range(MAX_CALLS + 150)]
    compare(both(cfg), cfg, requests)


def test_more_kinds_of_cars_than_the_travel_time_table_holds(both):
    """Sixteen different speeds on 100 floors: the board computes the missing travel times."""
    span = {"min": -9, "max": 90}
    cfg = make_cfg(building(floors=span, lobby_floor=0, elevators=[
        elevator(f"E{i:02d}", span if i % 3 else {"min": 0, "max": 60}, speed=1.0 + 0.13 * i, accel=0.4 + 0.02 * i,
                 std=0.3) for i in range(16)]))
    cfg, requests = traffic(cfg, "heavy", 500, 1.5)
    compare(both(cfg), cfg, requests)


@pytest.mark.parametrize("mean", [50.1, 62.4, 75.0, 80.1])
def test_people_to_plan_for(both, mean):
    """One car, everybody goes from 0 to 9: the first one who needs a second round shows the planned capacity."""
    for weight in (60, 200, 320.0, 7 * mean, 630, 846.6, 1000, 1275, 2000):
        cfg = make_cfg(building(elevators=[elevator("E1", weight=weight, persons=24)]))
        cfg = cfg.with_overrides(passengers=replace(cfg.passengers, mean_weight_kg=mean))
        allocator = both(cfg)
        allocator.configure(cfg.contract)
        for n in range(26):
            allocator.on_request(Request(0.0, f"R{n}", 0, 9))
        allocator.close()


# ------------------------------------------------------------------- random
def random_case(rng):
    """A random building with random settings."""
    low, high = rng.randint(-4, 0), rng.randint(4, 30)
    everywhere = {"min": low, "max": high}
    cars = []
    for i in range(rng.choice([1, 2, 3, 4, 5, 6, 10])):
        floors = everywhere if i == 0 or rng.random() < 0.5 else sorted(rng.sample(range(low, high + 1), 4))
        mean = rng.uniform(0.5, 2.0)
        cars.append(elevator(f"E{i}", floors, floors[0] if isinstance(floors, list) else low,
                             persons=rng.randint(1, 16), weight=rng.choice([100, 250.5, 320, 350.7, 630, 1000]),
                             speed=rng.uniform(0.4, 2.5), accel=rng.uniform(0.2, 1.0),
                             door_open=rng.choice([0, 1.3, 2]), door_close=rng.choice([0, 1.7, 2.5]), mean=mean,
                             minimum=mean / 2))
    cfg = make_cfg(building(elevators=cars, floors=everywhere))
    d, k, o = cfg.dispatcher, cfg.dispatcher.parking, cfg.dispatcher.objective
    if rng.random() < 0.5:
        k = replace(k, enabled=rng.random() < 0.8, idle_delay_s=rng.choice([0.0, 3.0]),
                    demand_window_s=rng.choice([45.0, 600.0]), lobby_prior_weight=rng.uniform(0, 2),
                    uniform_prior_weight=rng.uniform(0, 1), unavailable_prob=rng.uniform(0, 0.9),
                    busy_weight=rng.uniform(0, 2), min_gain_s=rng.choice([0.0, 0.5]))
        o = replace(o, wait_weight=rng.uniform(0, 2), ride_weight=rng.uniform(0, 2), fairness_threshold_s=20.0,
                    fairness_weight=rng.uniform(0, 0.2), route_end_weight=rng.uniform(0, 1),
                    route_end_load_weight=rng.uniform(0, 1))
    mean_weight = rng.choice([75.0, 62.4, 80.1, 50.1])
    return cfg.with_overrides(dispatcher=replace(d, parking=k, objective=o),
                              passengers=replace(cfg.passengers, mean_weight_kg=mean_weight))


@pytest.mark.parametrize("part", range(5))
def test_random_buildings_with_contradictory_reports(both, part):
    """Random calls and random, also impossible, reports: both twins believe the same things."""
    for seed in range(100 * part, 100 * part + 40):
        rng = random.Random(seed)
        cfg = random_case(rng)
        allocator = both(cfg, rng.choice(sorted(MODES)))
        allocator.configure(cfg.contract)
        now, last = 0.0, 0.0
        for n in range(150):
            now += rng.choice([0.0, 0.5, 3.0, 20.0, 60.0]) * rng.random()
            if rng.random() < 0.5:
                allocator.on_request(Request(now, f"R{n}", *rng.sample(cfg.elevators[0].floors, 2)))
                continue
            queue = tuple(rng.sample(cfg.floors, rng.choice([0, 0, 1, 2, 4])))
            floor = queue[0] if queue and rng.random() < 0.4 else rng.choice(cfg.floors)
            when = now if rng.random() < 0.9 else last          # sometimes older than what is known
            allocator.on_state(ElevatorState(rng.choice(cfg.elevators).id, when, floor, queue, 0, 0.0))
            last = now
        allocator.check_corrections()
        allocator.close()
