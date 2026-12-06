"""Integration + property-based invariants of complete simulations."""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from elevator_sim.dispatch import LOCAL_DISPATCHERS, create_dispatcher
from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.kinematics import rest_to_rest_time
from elevator_sim.model import Request
from elevator_sim.simulator import Simulation

from .conftest import make_cfg, run_sim


def lower_bound_journey(cfg, r: Request) -> float:
    e = cfg.elevators
    h = cfg.building.floor_height_m
    return (rest_to_rest_time(abs(r.target - r.src) * h, e.max_speed_mps, e.acceleration_mps2)
            + e.door_open_time_s)


def check_invariants(cfg, sim, res, reqs):
    assert res.completed, "not every passenger was delivered"
    assert len(res.passengers) == len(reqs)
    for p in res.passengers:
        assert p.request_time <= p.board_time <= p.arrival_time
        assert p.car_id is not None
        assert p.journey_time >= lower_bound_journey(cfg, Request(p.request_time, p.src, p.target)) - 1e-6
    cap = cfg.elevators.capacity_persons
    for car in range(cfg.elevators.count):
        events = []
        for p in res.passengers:
            if p.car_id == car:
                events += [(p.board_time, 1), (p.arrival_time, -1)]
        load = 0
        for _, d in sorted(events, key=lambda e: (e[0], e[1])):
            load += d
            assert 0 <= load <= cap
    # stop records consistent with passenger times
    for s in res.stops:
        assert s.boarded or s.alighted
    assert sum(len(s.boarded) for s in res.stops) == len(reqs)
    assert sum(len(s.alighted) for s in res.stops) == len(reqs)


@pytest.mark.parametrize("algorithm", sorted(LOCAL_DISPATCHERS))
@pytest.mark.parametrize("preset", ["full_day", "up_peak", "down_peak", "interfloor", "heavy"])
def test_invariants_all_algorithms(algorithm, preset):
    cfg = with_preset(make_cfg(), preset, 1200, seed=11)
    reqs = RequestGenerator(cfg).generate()
    sim, res = run_sim(cfg, reqs, algorithm)
    check_invariants(cfg, sim, res, reqs)


def test_simulation_is_deterministic(cfg):
    reqs = RequestGenerator(cfg).generate(0, 1200)
    _, a = run_sim(cfg, reqs)
    _, b = run_sim(cfg, reqs)
    assert [(p.car_id, p.journey_time) for p in a.passengers] == \
           [(p.car_id, p.journey_time) for p in b.passengers]


request_lists = st.lists(
    st.tuples(st.floats(min_value=0, max_value=300, allow_nan=False),
              st.integers(0, 19), st.integers(0, 19)).filter(lambda t: t[1] != t[2]),
    min_size=1, max_size=40)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(raw=request_lists, algorithm=st.sampled_from(sorted(LOCAL_DISPATCHERS)),
       monotone=st.booleans(), parking=st.booleans())
def test_property_random_request_lists(raw, algorithm, monotone, parking):
    cfg = make_cfg(monotone_ride=monotone, enabled=parking)
    reqs = sorted(Request(round(t, 2), s, d) for t, s, d in raw)
    sim, res = run_sim(cfg, reqs, algorithm)
    check_invariants(cfg, sim, res, reqs)


def test_invalid_requests_rejected(cfg):
    sim = Simulation(cfg, create_dispatcher(cfg))
    with pytest.raises(ValueError):
        sim.add_request(0, 3, 3)
    with pytest.raises(ValueError):
        sim.add_request(0, 0, 20)
    sim.advance_to(10)
    with pytest.raises(ValueError):
        sim.add_request(5, 0, 3)
    with pytest.raises(ValueError):
        sim.call_now(-1, 3)


def test_interactive_call_now(cfg):
    sim = Simulation(cfg, create_dispatcher(cfg))
    sim.advance_to(30)
    p = sim.call_now(13, 2)
    assert p.interactive and p.request_time == 30 and p.car_id is not None
    assert p.predicted_wait > 0
    sim.run()
    assert p.journey_time == pytest.approx(p.predicted_journey)


def test_events_are_emitted(cfg):
    kinds = []
    run_sim(cfg, [(0.0, 0, 5)], listeners=[lambda ev: kinds.append(ev.kind)])
    assert kinds[:1] == ["request"] and "board" in kinds and "alight" in kinds and "stop" in kinds


def test_clear_pending(cfg):
    sim = Simulation(cfg, create_dispatcher(cfg), [Request(10, 0, 5)])
    sim.clear_pending()
    sim.run()
    assert not sim.passengers


def test_metrics_values(cfg):
    _, res = run_sim(cfg, [(0.0, 0, 5), (0.0, 0, 7)])
    m = res.metrics
    assert m.requests == m.delivered == 2
    assert m.total_journey_s == pytest.approx(sum(p.journey_time for p in res.passengers))
    assert m.wait.max >= m.wait.mean >= 0
    assert "delivered 2/2" in m.summary()
