"""Shared fixtures and builders. Every test is deterministic (fixed seeds)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from elevator_sim.config import SimulationConfig, default_config
from elevator_sim.contract import ContractConfig, Request
from elevator_sim.dispatch import create_allocator
from elevator_sim.simulator import Simulation

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "build" / "host_dispatcher"


def elevator(eid: str = "E1", floors=None, initial_floor: int = 0, *, persons: int = 13, weight: float = 1000,
             speed: float = 0.7, accel: float = 0.3, door_open: float = 2.0, door_close: float = 2.5,
             mean: float = 1.0, std: float = 0.0, minimum: float = 0.4) -> dict:
    """One contract Elevator object."""
    return {"id": eid, "floors": floors if floors is not None else {"min": 0, "max": 19},
            "initial_floor": initial_floor, "max_weight_kg": weight, "max_persons": persons,
            "door_open_s": door_open, "door_close_s": door_close, "max_speed_floors_per_s": speed,
            "acceleration_floors_per_s2": accel,
            "boarding_time_s": {"mean": mean, "std": std, "min": minimum}}


def building(elevators=None, floors=None, seed: int = 42, **meta) -> dict:
    """A contract SimulationConfig dict (defaults: 20 floors, 4 identical cars at the lobby)."""
    b = {"name": "Test Tower", "floors": floors if floors is not None else {"min": 0, "max": 19},
         "elevators": elevators if elevators is not None else [elevator(f"E{i + 1}") for i in range(4)]}
    if meta:
        b["metadata"] = meta
    return {"seed": seed, "building": b}


def make_cfg(contract: dict | ContractConfig | None = None, *, parking: bool = True,
             std: float | None = None) -> SimulationConfig:
    """Repository settings + a contract building (default: the repo's building.json)."""
    cfg = default_config()
    if contract is not None:
        c = contract if isinstance(contract, ContractConfig) else ContractConfig.from_dict(contract)
        cfg = cfg.with_overrides(contract=c)
    if std is not None:
        d = cfg.contract.to_dict()
        for e in d["building"]["elevators"]:
            e["boarding_time_s"]["std"] = std
        cfg = cfg.with_overrides(contract=ContractConfig.from_dict(d))
    d = cfg.dispatcher
    sensors = replace(cfg.sensors, door_obstruction_probability=0.0)
    return cfg.with_overrides(sensors=sensors, dispatcher=replace(d, parking=replace(d.parking, enabled=parking)))


def reqs(*rows) -> list[Request]:
    """``reqs((t, src, dst), ...)`` -> contract Requests with ids R0001..."""
    return [Request(float(t), f"R{i + 1:04d}", s, d) for i, (t, s, d) in enumerate(rows)]


def run_sim(cfg: SimulationConfig, requests, algorithm: str = "mci", transport: str = "none", listeners=()):
    a = create_allocator(cfg, algorithm, transport)
    sim = Simulation(cfg, a, requests)
    sim.listeners.extend(listeners)
    try:
        return sim, sim.run(), a
    finally:
        a.close()


@pytest.fixture
def cfg() -> SimulationConfig:
    """Repo building with deterministic boarding (std 0)."""
    return make_cfg(std=0.0)


@pytest.fixture
def cfg_random() -> SimulationConfig:
    """Repo building exactly as shipped (random boarding std 0.3)."""
    return make_cfg()


@pytest.fixture(scope="session")
def native_binary() -> Path:
    """Build the host C++ allocator once per session (skip if no compiler)."""
    if shutil.which("make") is None or (shutil.which("clang++") is None and shutil.which("g++") is None
                                        and shutil.which("c++") is None):
        if not NATIVE.exists():
            pytest.skip("no C++ toolchain")
        return NATIVE
    r = subprocess.run(["make", "native"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.fail("native build failed:\n" + r.stdout + r.stderr)
    return NATIVE


@pytest.fixture(autouse=True)
def _collect_tk_garbage():
    """Free destroyed Tk windows on the main thread: the cyclic GC must not run them on a worker thread."""
    yield
    import gc
    gc.collect()
