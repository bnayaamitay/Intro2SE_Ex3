"""Shared fixtures. Every test is deterministic: fixed seeds, no door obstructions."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from elevator_sim.config import SimulationConfig, default_config
from elevator_sim.dispatch import create_dispatcher
from elevator_sim.model import Request
from elevator_sim.simulator import Simulation

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "build" / "host_dispatcher"


def make_cfg(**dispatcher_overrides) -> SimulationConfig:
    """Default config with noise-free sensors (so predictions are exact)."""
    cfg = default_config()
    sensors = replace(cfg.sensors, door_obstruction_probability=0.0)
    cfg = cfg.with_overrides(sensors=sensors)
    if dispatcher_overrides:
        d = cfg.dispatcher
        obj = replace(d.objective, **{k: v for k, v in dispatcher_overrides.items()
                                      if k in d.objective.__dataclass_fields__})
        con = replace(d.constraints, **{k: v for k, v in dispatcher_overrides.items()
                                        if k in d.constraints.__dataclass_fields__})
        park = replace(d.parking, **{k: v for k, v in dispatcher_overrides.items()
                                     if k in ("enabled",)})
        cfg = cfg.with_overrides(dispatcher=replace(d, objective=obj, constraints=con, parking=park))
    return cfg


@pytest.fixture
def cfg() -> SimulationConfig:
    return make_cfg()


@pytest.fixture
def cfg_no_park() -> SimulationConfig:
    return make_cfg(enabled=False)


def run_sim(cfg: SimulationConfig, requests, algorithm: str = "mci", transport: str = "none",
            parking: bool | None = None, listeners=()):
    d = create_dispatcher(cfg, algorithm, transport, parking)
    sim = Simulation(cfg, d, [r if isinstance(r, Request) else Request(*r) for r in requests])
    sim.listeners.extend(listeners)
    try:
        return sim, sim.run()
    finally:
        d.close()


@pytest.fixture(scope="session")
def native_binary() -> Path:
    """Build the host C++ dispatcher once per session (skip if no compiler)."""
    if not NATIVE.exists():
        if shutil.which("make") is None or (shutil.which("clang++") is None and shutil.which("g++") is None):
            pytest.skip("no C++ toolchain")
        r = subprocess.run(["make", "native"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            pytest.fail("native build failed:\n" + r.stdout + r.stderr)
    return NATIVE
