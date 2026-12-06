"""Regression: MCI must beat every baseline on the objective (mean journey time)."""

import statistics

import pytest

from elevator_sim.generator import RequestGenerator, with_preset

from .conftest import make_cfg, run_sim

BASELINES = ["greedy", "nearest", "round_robin"]


@pytest.mark.slow
@pytest.mark.parametrize("preset", ["full_day", "up_peak", "down_peak", "lunch", "interfloor", "heavy"])
def test_mci_beats_baselines(preset):
    scores = {a: [] for a in ["mci", *BASELINES]}
    for seed in range(3):
        cfg = with_preset(make_cfg(), preset, 1800, seed)
        reqs = RequestGenerator(cfg).generate()
        _, r = run_sim(cfg, reqs, "mci", parking=True)
        scores["mci"].append(r.metrics.journey.mean)
        for a in BASELINES:
            _, r = run_sim(cfg, reqs, a, parking=False)
            scores[a].append(r.metrics.journey.mean)
    mci = statistics.fmean(scores["mci"])
    for a in BASELINES:
        assert mci < statistics.fmean(scores[a]), f"{a} beat MCI on {preset}: {scores}"


def test_parking_helps_up_peak():
    cfg = with_preset(make_cfg(), "up_peak", 1800, 0)
    reqs = RequestGenerator(cfg).generate()
    _, on = run_sim(cfg, reqs, "mci", parking=True)
    _, off = run_sim(cfg, reqs, "mci", parking=False)
    assert on.metrics.wait.mean < off.metrics.wait.mean


def test_fairness_term_limits_worst_wait():
    cfg_f = with_preset(make_cfg(fairness_weight=0.2, fairness_threshold_s=30), "heavy", 1800, 1)
    cfg_n = with_preset(make_cfg(fairness_weight=0.0), "heavy", 1800, 1)
    reqs = RequestGenerator(cfg_f).generate()
    _, f = run_sim(cfg_f, reqs)
    _, n = run_sim(cfg_n, reqs)
    assert f.metrics.wait.max <= n.metrics.wait.max
