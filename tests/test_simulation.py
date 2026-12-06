"""End-to-end runs through the contract: invariants, determinism, twin exactness, quality."""

import statistics

import pytest

from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.io_formats import output_rows

from .conftest import building, elevator, make_cfg, run_sim

ALGOS = ["mci", "greedy", "nearest", "round_robin"]


def scenario(cfg, preset="lunch", duration=900, seed=None):
    c = with_preset(cfg, preset, duration, seed)
    return c, RequestGenerator(c).generate()


@pytest.mark.parametrize("algorithm", ALGOS)
def test_contract_invariants(cfg_random, algorithm):
    c, rq = scenario(cfg_random)
    _, res, _ = run_sim(c, rq, algorithm)
    assert res.completed and res.metrics.delivered == len(rq)
    by_id: dict[str, dict[str, float]] = {}
    for e in res.events:
        assert e.event not in by_id.setdefault(e.request_id, {}), "event repeated"
        by_id[e.request_id][e.event] = e.time_s
        if e.event in ("ASSIGN", "PICKUP"):
            assert e.floor == e.src
        else:
            assert e.floor == e.dst
    assert set(by_id) == {r.request_id for r in rq}
    for r in rq:
        t = by_id[r.request_id]
        assert t["ASSIGN"] == r.time_s <= t["PICKUP"] <= t["DROPOFF"]
    rows = output_rows(res.events)
    assert [(e.time_s) for e in rows] == sorted(e.time_s for e in rows)


def test_deterministic(cfg_random):
    c, rq = scenario(cfg_random, duration=600)
    a = run_sim(c, rq)[1]
    b = run_sim(c, rq)[1]
    assert a.events == b.events


def test_same_random_boarding_for_every_algorithm(cfg_random):
    """Fair comparison: a person's boarding time does not depend on the algorithm."""
    c, rq = scenario(cfg_random, duration=600)
    runs = [{p.request_id: p.board_s for p in run_sim(c, rq, a)[1].passengers} for a in ALGOS]
    assert all(r == runs[0] for r in runs[1:])


def test_seed_changes_randomness(cfg_random):
    c, rq = scenario(cfg_random, duration=600)
    a = run_sim(c, rq)[1]
    b = run_sim(c.with_seed(c.seed + 1), rq)[1]
    assert [p.board_s for p in a.passengers] != [p.board_s for p in b.passengers]


@pytest.mark.parametrize("algorithm", ALGOS)
def test_twin_needs_no_correction_without_randomness(cfg, algorithm):
    c, rq = scenario(cfg, "heavy", 900)
    _, res, alloc = run_sim(c, rq, algorithm)
    assert res.completed and alloc.corrections == 0


def test_twin_resyncs_with_random_boarding(cfg_random):
    c, rq = scenario(cfg_random, "heavy", 900)
    _, res, alloc = run_sim(c, rq)
    assert res.completed and alloc.corrections > 0


def test_twin_survives_foreign_stop_order():
    """A building whose controller orders stops differently: queue reports re-order the twin."""
    import types

    from elevator_sim import simulator as sim_mod
    from elevator_sim.dispatch import TwinAllocator
    from elevator_sim.dispatch.planner import MODE_SELFISH

    cfg = make_cfg(std=0.3)
    c, rq = scenario(cfg, "heavy", 600)
    alloc = TwinAllocator(c.settings)
    sim = sim_mod.Simulation(c, alloc, rq)
    real_admit = sim_mod.Simulation.admit

    def selfish_admit(self, p, car_id):         # only the *building* inserts stops differently
        sim_mod.MODE_MARGINAL = MODE_SELFISH
        try:
            real_admit(self, p, car_id)
        finally:
            sim_mod.MODE_MARGINAL = 0

    sim.admit = types.MethodType(selfish_admit, sim)
    res = sim.run()
    assert res.completed and alloc.corrections > 0


def test_mixed_building_with_basement_and_express():
    b = building(floors={"min": -3, "max": 15}, lobby_floor=0, elevators=[
        elevator("A", {"min": -3, "max": 15}, 0, std=0.3),
        elevator("B", {"min": -3, "max": 5}, -3, std=0.3, speed=0.5),
        elevator("X", [0, 10, 11, 12, 13, 14, 15], 0, std=0.3, speed=1.2, accel=0.5)])
    cfg = make_cfg(b)
    c, rq = scenario(cfg, "full_day", 1800)
    assert any(r.src < 0 or r.dst < 0 for r in rq)
    _, res, _ = run_sim(c, rq)
    assert res.completed
    ids = {e.request_id: e.elevator_id for e in res.events if e.event == "ASSIGN"}
    for r in rq:
        spec = next(e for e in c.elevators if e.id == ids[r.request_id])
        assert spec.serves(r.src) and spec.serves(r.dst)


@pytest.mark.slow
def test_mci_beats_baselines_on_heavy_traffic(cfg_random):
    journeys = {a: [] for a in ALGOS}
    for seed in (1, 2):
        c, rq = scenario(cfg_random, "heavy", 1800, seed)
        for a in ALGOS:
            journeys[a].append(run_sim(c, rq, a)[1].metrics.journey.mean)
    mean = {a: statistics.fmean(v) for a, v in journeys.items()}
    for other in ("greedy", "nearest", "round_robin"):
        assert mean["mci"] < 0.85 * mean[other], (other, mean)      # at least 15 % better


def test_parking_moves_idle_cars_off_the_lobby(cfg):
    from elevator_sim.contract import Request
    events = []
    sim, res, _ = run_sim(cfg, [Request(0.0, "R1", 0, 3)], listeners=[events.append])
    sim.advance_to(sim.now + 60)
    parks = [e for e in events if e.kind == "park"]
    assert parks and any(e.floor != 0 for e in parks)
    floors = sorted(car.floor for car in sim.elevators)
    assert len(set(floors)) > 1                          # cars spread through the building
