"""Benchmark: every algorithm x traffic preset x seed, same request lists for all."""

from __future__ import annotations

import os
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from .config import SimulationConfig
from .dispatch import create_allocator
from .generator import RequestGenerator, with_preset
from .simulator import Simulation

# (label, algorithm, parking)
CONTENDERS = [
    ("MCI + parking (ours)", "mci", True),
    ("MCI, no parking", "mci", False),
    ("Greedy (selfish ETA)", "greedy", False),
    ("Nearest car", "nearest", False),
    ("Round robin", "round_robin", False),
]


@dataclass
class Row:
    preset: str
    label: str
    requests: float
    wait_mean: float
    wait_p95: float
    wait_max: float
    journey_mean: float
    journey_p95: float
    stops: float
    cpu_ms_per_request: float


def _run_one(job: tuple[SimulationConfig, str, int, float, str, str, bool]):
    cfg, preset, seed, duration, label, alg, parking = job
    c = with_preset(cfg, preset, duration, seed)
    if not parking:
        d = c.dispatcher
        c = c.with_overrides(dispatcher=replace(d, parking=replace(d.parking, enabled=False)))
    reqs = RequestGenerator(c).generate()
    t0 = time.perf_counter()
    m = Simulation(c, create_allocator(c, alg, "none"), reqs).run().metrics
    return preset, label, m, (time.perf_counter() - t0) * 1000 / max(1, len(reqs))


def run_benchmark(cfg: SimulationConfig, presets: list[str], seeds: int = 5, duration: float = 3600,
                  out_md: str | None = None, verbose: bool = True, workers: int | None = None) -> list[Row]:
    jobs = [(cfg, p, s, duration, label, alg, parking)
            for p in presets for s in range(seeds) for label, alg, parking in CONTENDERS]
    workers = workers or min(len(jobs), os.cpu_count() or 1)
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            results = list(ex.map(_run_one, jobs))
    else:
        results = [_run_one(j) for j in jobs]
    rows: list[Row] = []
    f = statistics.fmean
    for preset in presets:
        for label, _, _ in CONTENDERS:
            ms = [(m, cpu) for p, lab, m, cpu in results if p == preset and lab == label]
            rows.append(Row(preset, label, f([m.requests for m, _ in ms]),
                            f([m.wait.mean for m, _ in ms]), f([m.wait.p95 for m, _ in ms]),
                            f([m.wait.max for m, _ in ms]), f([m.journey.mean for m, _ in ms]),
                            f([m.journey.p95 for m, _ in ms]), f([sum(m.stops_per_car) for m, _ in ms]),
                            f([c for _, c in ms])))
            if verbose:
                r = rows[-1]
                print(f"{preset:11s} {label:22s} wait {r.wait_mean:6.1f}s (p95 {r.wait_p95:6.1f}) "
                      f"journey {r.journey_mean:6.1f}s (p95 {r.journey_p95:6.1f})", flush=True)
    if out_md:
        write_markdown(out_md, rows, cfg, seeds, duration)
    return rows


def write_markdown(path: str, rows: list[Row], cfg: SimulationConfig, seeds: int, duration: float) -> None:
    e = cfg.elevators[0]
    lines = [
        "# Benchmark results",
        "",
        f"Building '{cfg.building.name}': {cfg.num_floors} floors, {len(cfg.elevators)} cars "
        f"(e.g. {e.id}: {e.max_persons} persons, {e.max_speed} floors/s, {e.acceleration} floors/s^2, "
        f"boarding N({e.boarding.mean}, {e.boarding.std}) s). Each cell is the mean over "
        f"{seeds} seeds of {duration:.0f} s of traffic; all algorithms see the same request lists "
        f"and the same random boarding times. Allocation goes through the class contract "
        f"(Request -> Response, ElevatorState reports).",
        "",
        "Times in seconds. *Journey* = call -> arrival at destination (the objective).",
        "",
    ]
    for preset in dict.fromkeys(r.preset for r in rows):
        sub = [r for r in rows if r.preset == preset]
        best = min(r.journey_mean for r in sub)
        lines += [f"## {preset} (~{sub[0].requests:.0f} requests/run)", "",
                  "| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for r in sub:
            j = f"**{r.journey_mean:.1f}**" if r.journey_mean == best else f"{r.journey_mean:.1f}"
            lines.append(f"| {r.label} | {r.wait_mean:.1f} | {r.wait_p95:.1f} | {r.wait_max:.1f} | {j} | "
                         f"{r.journey_p95:.1f} | {r.stops:.0f} | {r.cpu_ms_per_request:.2f} |")
        lines.append("")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines), encoding="utf-8")
