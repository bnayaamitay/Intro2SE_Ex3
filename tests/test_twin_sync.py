"""The digital twin under perfect, faulty and missing reports, and in full or overloaded buildings."""

import random
from collections import Counter
from dataclasses import replace

import pytest

from elevator_sim.contract import ElevatorState, Request
from elevator_sim.dispatch import TwinAllocator, choose_car
from elevator_sim.dispatch.allocator import MAX_LIVE, Allocator
from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.model import CarPhase
from elevator_sim.simulator import Simulation

from .conftest import building, elevator, make_cfg, run_sim


def hotel(std=0.3, weight=1000):
    """40 floors with basements, six cars in zones."""
    high = [0, *range(18, 37)]
    return make_cfg(building(floors={"min": -3, "max": 36}, lobby_floor=0, elevators=[
        elevator("A", {"min": -3, "max": 36}, speed=1.6, accel=0.45, std=std, weight=weight),
        elevator("B", {"min": -3, "max": 36}, speed=1.6, accel=0.45, std=std, weight=weight),
        elevator("C", {"min": 0, "max": 18}, speed=1.0, accel=0.35, std=std, weight=weight),
        elevator("D", {"min": 0, "max": 18}, 9, speed=1.0, accel=0.35, std=std, weight=weight),
        elevator("E", high, 18, speed=2.2, accel=0.5, std=std, weight=weight),
        elevator("F", high, speed=2.2, accel=0.5, std=std, weight=weight)]))


def clinic(std=0.6, weights=(320, 480)):
    """Two small slow cars."""
    slow = {"door_open": 3.0, "door_close": 3.5, "mean": 2.0, "std": std, "minimum": 0.8}
    return make_cfg(building(floors={"min": -1, "max": 7}, lobby_floor=0, elevators=[
        elevator("A", {"min": -1, "max": 7}, persons=4, weight=weights[0], speed=0.5, accel=0.25, **slow),
        elevator("B", {"min": -1, "max": 7}, 3, persons=6, weight=weights[1], speed=0.4, accel=0.2, **slow)]))


def traffic(cfg, preset, duration, rate=1.0, seed=None):
    c = with_preset(cfg, preset, duration, seed)
    phases = tuple(replace(p, rate_per_min=p.rate_per_min * rate) for p in RequestGenerator(c).phases)
    c = c.with_overrides(traffic=replace(c.traffic, preset=None, phases=phases))
    return c, RequestGenerator(c).generate()


def assert_everybody_served(cfg, requests, result):
    """All delivered by a car that serves them, and every PICKUP / DROPOFF happens at a STOP."""
    assert result.completed
    people = {e.request_id.split(".")[0] for e in result.events if e.event == "DROPOFF"}
    assert people == {r.request_id for r in requests}
    cars = {e.id: e for e in cfg.elevators}
    for e in result.events:
        assert cars[e.elevator_id].serves(e.src) and cars[e.elevator_id].serves(e.dst)
    stops = {(cfg.elevators[s.car_id].id, s.floor, t) for s in result.stops for t, _, _ in s.exchanges}
    for e in result.events:
        if e.event in ("PICKUP", "DROPOFF"):
            assert (e.elevator_id, e.floor, e.time_s) in stops


# ------------------------------------------------------------ perfect reports
@pytest.mark.parametrize("make, rate", [(lambda: make_cfg(std=0.0), 1.0), (lambda: hotel(0.0, 99999), 1.0),
                                        (lambda: clinic(0.0, (99999, 99999)), 0.4)], ids=["default", "hotel", "clinic"])
@pytest.mark.parametrize("preset", ["full_day", "up_peak", "down_peak", "lunch", "interfloor", "heavy"])
def test_twin_is_never_corrected_without_randomness(make, rate, preset):
    """Includes parking: the twin predicts every move of an idle car."""
    c, rq = traffic(make(), preset, 1800, rate)
    _, res, alloc = run_sim(c, rq)
    assert res.completed and len(rq) > 20
    assert alloc.corrections == 0


def test_twin_knows_where_idle_cars_are(cfg_random):
    """Random boarding times: at every call, idle cars are where the twin has them."""
    class Probe(TwinAllocator):
        errors: list[float] = []

        def on_request(self, req):
            self.twin.advance_to(req.time_s)
            for real, twin in zip(self.sim.elevators, self.twin.elevators):
                if not real.plan:
                    self.errors.append(abs(real.position(req.time_s)[0] - twin.position(req.time_s)[0]))
            return super().on_request(req)

    c, rq = traffic(cfg_random, "full_day", 3600)
    alloc = Probe(c.settings)
    alloc.sim = sim = Simulation(c, alloc, rq)
    assert sim.run().completed
    assert len(alloc.errors) > 100 and sum(alloc.errors) / len(alloc.errors) < 0.2


# -------------------------------------------------------------------- faults
class FaultyLink(Allocator):
    """Loses, delays and repeats reports, and can restart the allocator without telling it the past."""
    name = "faulty"

    def __init__(self, inner, *, drop=0.0, late=0.0, twice=0.0, reboot_at=None, mute=None, seed=1):
        self.inner, self.rng = inner, random.Random(seed)
        self.drop, self.late, self.twice, self.reboot_at, self.mute = drop, late, twice, reboot_at, mute
        self.waiting: list[tuple[float, int, ElevatorState]] = []
        self.sent = 0

    def configure(self, config):
        self.config = config
        self.inner.configure(config)

    def _deliver(self, now):
        due = sorted(m for m in self.waiting if m[0] <= now)
        self.waiting = [m for m in self.waiting if m[0] > now]
        for _, _, state in due:
            self.inner.on_state(state)

    def on_request(self, req):
        if self.reboot_at is not None and req.time_s >= self.reboot_at:
            self.reboot_at = None
            self.inner.configure(self.config)
        self._deliver(req.time_s)
        return self.inner.on_request(req)

    def on_state(self, state):
        self._deliver(state.time_s)
        self.sent += 1
        if self.rng.random() < self.drop or (self.mute is not None and self.mute(state)):
            return
        if self.rng.random() < self.late:
            self.waiting.append((state.time_s + self.rng.uniform(0.5, 5.0), self.sent, state))
            return
        self.inner.on_state(state)
        if self.rng.random() < self.twice:
            self.inner.on_state(state)


FAULTS = {"30% lost": {"drop": 0.3}, "60% lost": {"drop": 0.6}, "no reports": {"drop": 1.0},
          "30% late": {"late": 0.3}, "30% twice": {"twice": 0.3}, "reboot": {"reboot_at": 700.0},
          "everything": {"drop": 0.3, "late": 0.3, "twice": 0.3, "reboot_at": 700.0}}


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("make, rate", [(make_cfg, 1.0), (hotel, 1.0), (clinic, 0.4)],
                         ids=["default", "hotel", "clinic"])
def test_faulty_reports_never_stop_the_service(make, rate, fault):
    c, rq = traffic(make(), "heavy", 1500, rate)
    good = run_sim(c, rq)[1]
    res = Simulation(c, FaultyLink(TwinAllocator(c.settings), **FAULTS[fault]), rq).run()
    assert_everybody_served(c, rq, res)
    assert res.metrics.journey.mean < 1.25 * good.metrics.journey.mean


def test_repeated_and_old_reports_change_nothing(cfg_random):
    c, rq = traffic(cfg_random, "lunch", 900)
    plain = run_sim(c, rq)[1]

    class Echo(TwinAllocator):
        previous = None

        def on_state(self, state):
            super().on_state(state)
            before = self.corrections
            if self.previous is not None and self.previous.time_s < state.time_s \
                    and self.previous.elevator_id == state.elevator_id:
                super().on_state(self.previous)             # older than what is known
            assert self.corrections == before
            self.previous = state

    assert Simulation(c, Echo(c.settings), rq).run().events == plain.events


def assigned(result, start, end):
    return Counter(e.elevator_id for e in result.events if e.event == "ASSIGN" and start <= e.time_s < end)


def test_silent_car_gets_only_probes_and_returns_after_a_report(cfg_random):
    c, rq = traffic(cfg_random, "heavy", 3600)
    link = FaultyLink(TwinAllocator(c.settings), mute=lambda s: s.elevator_id == "E2" and 600 <= s.time_s < 2400)
    res = Simulation(c, link, rq).run()
    assert_everybody_served(c, rq, res)
    during, after = assigned(res, 800, 2400), assigned(res, 2500, 3600)
    assert during["E2"] <= 5 < 20 < min(during[e] for e in ("E1", "E3", "E4"))      # pauses 60, 120, 240 ... s
    assert after["E2"] > 10


def test_all_cars_silent_still_answers(cfg_random):
    c, rq = traffic(cfg_random, "heavy", 1800)
    res = Simulation(c, FaultyLink(TwinAllocator(c.settings), mute=lambda s: s.time_s >= 300), rq).run()
    assert_everybody_served(c, rq, res)
    assert len(assigned(res, 600, 1800)) == 4               # nobody is singled out


def test_only_car_of_a_zone_is_used_even_when_silent():
    cars = [elevator("LOW", {"min": 0, "max": 9}), elevator("HIGH", [0, *range(10, 20)])]
    cfg = make_cfg(building(elevators=cars))
    alloc = TwinAllocator(cfg.settings)
    alloc.configure(cfg.contract)
    alloc.on_state(ElevatorState("LOW", 0.0, 0, (), 0, 0.0))
    for i in range(8):                                      # HIGH never reports anything
        assert alloc.on_request(Request(60.0 * i, f"R{i}", 0, 15)).elevator_id == "HIGH"
    assert alloc.sync.silent() == (1,)
    with pytest.raises(RuntimeError):
        alloc.on_request(Request(600.0, "R9", 5, 15))       # no car serves both floors


def test_building_that_never_parks_is_recognised(cfg_random):
    """The settings say that idle cars park, but this building leaves them where they are."""
    c, rq = traffic(cfg_random, "full_day", 3600)
    alloc = TwinAllocator(c.settings)
    sim = Simulation(c, alloc, rq)
    sim.auto_park = False
    assert_everybody_served(c, rq, sim.run())
    assert alloc.sync.parking_votes <= 0 and not alloc.twin.auto_park
    sim = Simulation(c, alloc, rq)                          # configured again: one that does park
    sim.run()
    assert alloc.twin.auto_park


def test_twin_never_boards_people_while_the_doors_close():
    """The reported order changes during a dwell: the exchange at this stop is over, so a new passenger
    who also starts here needs a later stop."""
    cfg = make_cfg(building(elevators=[elevator("E1")]), parking=False)
    alloc = TwinAllocator(cfg.settings)
    alloc.configure(cfg.contract)
    alloc.on_request(Request(0.0, "R1", 0, 9))
    alloc.on_state(ElevatorState("E1", 2.5, 0, (0, 5, 9), 1, 75.0))     # doors open since 2.0
    car = alloc.twin.elevators[0]
    assert car.phase == CarPhase.DWELL
    assert [(s.floor, s.pickups, s.dropoffs) for s in car.plan] == [(0, [], []), (5, [], []), (9, [], [0])]


# --------------------------------------------------------------- hard limits
def test_overloaded_clinic_serves_everybody():
    c, rq = traffic(clinic(), "heavy", 3600, 0.4 * 1.6)
    _, res, _ = run_sim(c, rq)
    assert len(rq) > 100
    assert_everybody_served(c, rq, res)


def test_full_passenger_table_still_answers(cfg):
    """More live passengers than the board can follow: valid answers, and the twin recovers."""
    alloc = TwinAllocator(cfg.settings)
    decisions = []
    alloc.decision_sink = decisions.append
    rq = [Request(0.1 * i, f"R{i:03d}", i % 3, 5 + i % 14) for i in range(MAX_LIVE + 40)]
    sim = Simulation(cfg, alloc, rq)
    sim.advance_to(rq[-1].time_s)
    assert alloc.twin.live_passengers() <= MAX_LIVE < sim.live_passengers()
    assert all(c.score is None for c in decisions[-1].cars) and decisions[-1].winner
    assert len({d.winner for d in decisions[MAX_LIVE:]}) > 1        # spread by finishing time
    assert_everybody_served(cfg, rq, sim.run())
    assert alloc.twin.live_passengers() == 0


def test_contradictory_reports_never_break_the_twin():
    """Random queues and floors, also impossible ones: every call still gets a car that serves it."""
    for seed in range(60):
        rng = random.Random(seed)
        cfg = make_cfg(building(elevators=[elevator(f"E{i}", weight=rng.choice([320, 1000]))
                                           for i in range(rng.randint(1, 4))]))
        alloc = TwinAllocator(cfg.settings)
        alloc.configure(cfg.contract)
        now = 0.0
        for n in range(80):
            now += rng.choice([0.0, 0.5, 3.0, 20.0, 60.0]) * rng.random()
            if rng.random() < 0.5:
                src, dst = rng.sample(cfg.floors, 2)
                assert alloc.on_request(Request(now, f"R{n}", src, dst)).elevator_id in {e.id for e in cfg.elevators}
            else:
                queue = tuple(rng.sample(cfg.floors, rng.choice([0, 0, 1, 2, 5])))
                floor = queue[0] if queue and rng.random() < 0.4 else rng.choice(cfg.floors)
                alloc.on_state(ElevatorState(rng.choice(cfg.elevators).id, now, floor, queue, 0, 0.0))
            for car in alloc.twin.elevators:
                if car.in_door_phase:
                    assert car.plan[0].floor == car.floor
                elif car.phase == CarPhase.MOVING:
                    assert car.profile.target == (car.plan[0].floor if car.plan else car.park_target)


def test_skipped_cars_are_not_considered(cfg):
    alloc = TwinAllocator(cfg.settings)
    alloc.configure(cfg.contract)
    twin = alloc.twin
    p = twin.register(Request(0.0, "R1", 0, 9))
    view, trace = twin.view(), []
    pv = view.passengers[p.pid]
    assert choose_car(view, pv, alloc.params, alloc.mode)[0] == 0
    assert choose_car(view, pv, alloc.params, alloc.mode, trace=trace, skip=(0, 2))[0] == 1
    assert [i for i, _ in trace] == [1, 3]
    assert choose_car(view, pv, alloc.params, alloc.mode, skip=range(4)) is None
