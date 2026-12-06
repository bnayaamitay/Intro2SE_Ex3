from dataclasses import replace

import pytest

from elevator_sim.config import SimulationConfig, TrafficPhase
from elevator_sim.generator import PRESETS, RequestGenerator, preset_phases, with_preset


def test_deterministic_for_same_seed(cfg):
    assert RequestGenerator(cfg).generate() == RequestGenerator(cfg).generate()
    assert RequestGenerator(cfg, seed=1).generate() != RequestGenerator(cfg, seed=2).generate()


def test_requests_are_valid_and_sorted(cfg):
    reqs = RequestGenerator(cfg).generate()
    assert reqs == sorted(reqs)
    for r in reqs:
        assert 0 <= r.src < cfg.num_floors and 0 <= r.target < cfg.num_floors
        assert r.src != r.target
        assert 0 <= r.time < cfg.traffic.duration_s


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset_generates(cfg, preset):
    reqs = RequestGenerator(with_preset(cfg, preset, 1800)).generate()
    assert len(reqs) > 0


def test_rate_matches_poisson_expectation(cfg):
    c = with_preset(cfg, "heavy", 3600)   # 12 calls/min
    counts = [len(RequestGenerator(c, seed=s).generate()) for s in range(10)]
    mean = sum(counts) / len(counts)
    assert 12 * 60 * 0.93 < mean < 12 * 60 * 1.07


def test_mix_proportions_up_peak(cfg):
    c = with_preset(cfg, "up_peak", 7200)
    reqs = RequestGenerator(c).generate()
    up = sum(1 for r in reqs if r.src == cfg.building.lobby_floor) / len(reqs)
    assert 0.80 < up < 0.90


def test_floor_weights_respected(cfg):
    w = [0.0] * cfg.num_floors
    w[5] = 1.0
    t = replace(cfg.traffic, floor_weights=tuple(w), preset="up_peak", duration_s=600)
    reqs = RequestGenerator(cfg.with_overrides(traffic=t)).generate()
    assert all(r.target in (0, 5) and r.src in (0, 5) for r in reqs)


def test_window_filter(cfg):
    reqs = RequestGenerator(cfg).generate(100, 200)
    assert all(100 <= r.time < 200 for r in reqs)


def test_unknown_preset():
    with pytest.raises(ValueError):
        preset_phases("rush-hour-on-mars", 100)


def test_two_floor_building_has_no_interfloor():
    cfg = SimulationConfig.from_dict({"building": {"num_floors": 2},
                                      "elevators": {"count": 1},
                                      "traffic": {"preset": "interfloor", "duration_s": 600}})
    reqs = RequestGenerator(cfg).generate()
    assert reqs and all({r.src, r.target} == {0, 1} for r in reqs)


def test_explicit_phases_used(cfg):
    t = replace(cfg.traffic, preset=None, phases=(TrafficPhase("only-down", 0, 600, 10, {"down": 1}),))
    reqs = RequestGenerator(cfg.with_overrides(traffic=t)).generate()
    assert reqs and all(r.target == cfg.building.lobby_floor for r in reqs)
