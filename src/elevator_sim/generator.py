"""Automatic generator of time-based requests (``time, src, target``) from the JSON.

Arrivals follow a piece-wise homogeneous Poisson process: each traffic phase has
its own rate (calls/min) and a mix of call types:

* ``up``    - lobby -> upper floor  (morning arrival)
* ``down``  - upper floor -> lobby  (evening departure)
* ``inter`` - upper floor -> another upper floor

Upper floors are drawn proportionally to ``traffic.floor_weights`` (uniform when
null).  Only pairs that some elevator serves are produced (contract rule 6).
Output is fully determined by the contract ``seed``; ids are zero-padded
(``R0001``…) so text order equals numeric order.
"""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Sequence

from .config import SimulationConfig, TrafficPhase
from .contract import Request

# Presets: (name, fraction_start, fraction_end, rate_per_min, mix)
PRESETS: dict[str, list[tuple[str, float, float, float, dict[str, float]]]] = {
    "up_peak":    [("up-peak", 0, 1, 8.0, {"up": 0.85, "down": 0.05, "inter": 0.10})],
    "down_peak":  [("down-peak", 0, 1, 8.0, {"up": 0.05, "down": 0.85, "inter": 0.10})],
    "lunch":      [("lunch", 0, 1, 6.0, {"up": 0.45, "down": 0.45, "inter": 0.10})],
    "interfloor": [("inter-floor", 0, 1, 4.0, {"up": 0.10, "down": 0.10, "inter": 0.80})],
    "light":      [("light", 0, 1, 1.5, {"up": 0.34, "down": 0.33, "inter": 0.33})],
    "heavy":      [("heavy", 0, 1, 12.0, {"up": 0.40, "down": 0.40, "inter": 0.20})],
    "full_day": [
        ("morning up-peak", 0.00, 0.25, 6.0, {"up": 0.80, "down": 0.05, "inter": 0.15}),
        ("mid-morning",     0.25, 0.50, 3.0, {"up": 0.30, "down": 0.30, "inter": 0.40}),
        ("lunch",           0.50, 0.75, 5.0, {"up": 0.40, "down": 0.40, "inter": 0.20}),
        ("evening down",    0.75, 1.00, 5.0, {"up": 0.05, "down": 0.80, "inter": 0.15}),
    ],
}


def preset_phases(name: str, duration_s: float, rate_scale: float = 1.0) -> tuple[TrafficPhase, ...]:
    try:
        spec = PRESETS[name]
    except KeyError:
        raise ValueError(f"unknown traffic preset {name!r}; choose from {sorted(PRESETS)}")
    return tuple(TrafficPhase(n, a * duration_s, b * duration_s, r * rate_scale, dict(m))
                 for n, a, b, r, m in spec)


class RequestGenerator:
    def __init__(self, cfg: SimulationConfig, seed: int | None = None):
        self.cfg = cfg
        t = cfg.traffic
        self.seed = cfg.seed if seed is None else seed
        self.lobby = cfg.lobby
        fw = t.floor_weights or {}
        self.upper = [f for f in cfg.floors if f != self.lobby]
        self.upper_w = [fw.get(f, 1.0 if not fw else 0.0) for f in self.upper]
        if sum(self.upper_w) <= 0:
            raise ValueError("floor_weights give zero weight to every non-lobby floor")
        if t.preset:
            self.phases = preset_phases(t.preset, t.duration_s)
        elif t.phases:
            self.phases = tuple(t.phases)
        else:
            self.phases = preset_phases("full_day", t.duration_s)

    def generate(self, t0: float = 0.0, t1: float | None = None, prefix: str = "R") -> list[Request]:
        """All requests with ``t0 <= time < t1`` (default: the whole traffic duration)."""
        rng = random.Random(self.seed)
        t1 = self.cfg.traffic.duration_s if t1 is None else t1
        raw: list[tuple[float, int, int]] = []
        for ph in self.phases:
            lam = ph.rate_per_min / 60.0
            if lam <= 0:
                continue
            t = ph.start_s
            while True:
                t += rng.expovariate(lam)
                if t >= ph.end_s:
                    break
                src, dst = self._draw_pair(rng, ph.mix)
                if t0 <= t < t1:
                    raw.append((round(t, 2), src, dst))
        raw.sort()
        width = max(4, len(str(len(raw))))
        return [Request(t, f"{prefix}{i + 1:0{width}d}", s, d) for i, (t, s, d) in enumerate(raw)]

    def _draw_pair(self, rng: random.Random, mix) -> tuple[int, int]:
        b = self.cfg.building
        for _ in range(1000):
            src, dst = self._draw_raw(rng, mix)
            if b.can_serve(src, dst):
                return src, dst
        raise ValueError("cannot draw a request that any elevator serves - check elevator floors")

    def _draw_raw(self, rng: random.Random, mix) -> tuple[int, int]:
        kinds = [k for k in ("up", "down", "inter") if mix.get(k, 0) > 0]
        if sum(1 for w in self.upper_w if w > 0) < 2:   # inter-floor needs two distinct floors
            kinds = [k for k in kinds if k != "inter"] or ["up", "down"]
        kind = rng.choices(kinds, weights=[mix.get(k, 1.0) for k in kinds])[0]
        if kind == "up":
            return self.lobby, self._upper(rng)
        if kind == "down":
            return self._upper(rng), self.lobby
        src = self._upper(rng)
        dst = src
        while dst == src:
            dst = self._upper(rng)
        return src, dst

    def _upper(self, rng: random.Random) -> int:
        return rng.choices(self.upper, weights=self.upper_w)[0]


def with_preset(cfg: SimulationConfig, preset: str | None = None, duration_s: float | None = None,
                seed: int | None = None) -> SimulationConfig:
    """Convenience: copy of ``cfg`` with a different traffic preset/duration/seed."""
    t = cfg.traffic
    t = replace(t, preset=preset if preset is not None else t.preset,
                duration_s=duration_s if duration_s is not None else t.duration_s)
    out = cfg.with_overrides(traffic=t)
    return out.with_seed(seed) if seed is not None else out


def describe(requests: Sequence[Request]) -> str:
    if not requests:
        return "0 requests"
    span = requests[-1].time_s - requests[0].time_s
    return f"{len(requests)} requests over {span:.0f}s"
