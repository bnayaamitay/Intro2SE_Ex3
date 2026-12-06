"""Exact 1-D car kinematics (trapezoidal velocity profile, symmetric accel/decel).

The same closed-form ``travel_time`` is used by the planner (to *predict*) and by
``MotionProfile`` (to *execute*), so predictions and simulation agree exactly when
nothing unexpected happens.  The C++ firmware implements the identical formulas.

Conventions: positions in metres (floor ``f`` is at ``f * floor_height``),
velocity is signed (+ = up), every motion ends at rest on the target.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

EPS = 1e-9


def rest_to_rest_time(distance: float, vmax: float, accel: float) -> float:
    """Time to travel ``distance`` (>= 0) starting and ending at rest."""
    d = abs(distance)
    if d <= EPS:
        return 0.0
    d_full = vmax * vmax / accel  # accelerate to vmax then brake to 0
    if d >= d_full:
        return 2.0 * vmax / accel + (d - d_full) / vmax
    return 2.0 * math.sqrt(d / accel)


def travel_time(x0: float, v0: float, target: float, vmax: float, accel: float) -> float:
    """Time to go from state (x0, v0) to rest at ``target``.

    If the car cannot stop in time (moving away, or braking distance too long) it
    first brakes to rest and then performs a rest-to-rest move back to the target.
    """
    dx = target - x0
    if abs(v0) <= EPS:
        return rest_to_rest_time(dx, vmax, accel)
    s = 1.0 if dx > 0 else -1.0
    u = v0 * s                        # speed component towards the target
    d = abs(dx)
    brake = u * u / (2.0 * accel)
    if u > 0 and brake <= d + EPS:
        vp = math.sqrt(accel * d + u * u / 2.0)
        if vp <= vmax:
            return (vp - u) / accel + vp / accel
        d_acc = (vmax * vmax - u * u) / (2.0 * accel)
        d_dec = vmax * vmax / (2.0 * accel)
        return (vmax - u) / accel + (d - d_acc - d_dec) / vmax + vmax / accel
    # brake first, then come back
    t_brake = abs(v0) / accel
    x_stop = x0 + math.copysign(v0 * v0 / (2.0 * accel), v0)
    return t_brake + rest_to_rest_time(target - x_stop, vmax, accel)


def stopping_position(x0: float, v0: float, accel: float) -> float:
    """Where the car comes to rest if it brakes now."""
    return x0 + math.copysign(v0 * v0 / (2.0 * accel), v0) if abs(v0) > EPS else x0


def leg_directions(x0: float, v0: float, target: float, accel: float) -> tuple[int, ...]:
    """Directions (+1/-1) the car moves in while executing ``travel_time``'s profile."""
    dx = target - x0
    if abs(v0) <= EPS:
        return () if abs(dx) <= EPS else ((1 if dx > 0 else -1),)
    s = 1 if dx > 0 else -1
    u = v0 * s
    if u > 0 and u * u / (2.0 * accel) <= abs(dx) + EPS:
        return (s,)
    dv = 1 if v0 > 0 else -1
    back = target - stopping_position(x0, v0, accel)
    if abs(back) <= EPS:
        return (dv,)
    return (dv, 1 if back > 0 else -1)


@dataclass(frozen=True)
class _Phase:
    duration: float
    x0: float
    v0: float
    a: float

    def at(self, t: float) -> tuple[float, float]:
        return self.x0 + self.v0 * t + 0.5 * self.a * t * t, self.v0 + self.a * t


class MotionProfile:
    """Piecewise-constant-acceleration trajectory from (x0, v0) to rest at ``target``."""

    def __init__(self, x0: float, v0: float, target: float, vmax: float, accel: float):
        self.x0, self.v0, self.target = x0, v0, target
        self.vmax, self.accel = vmax, accel
        self.phases: list[_Phase] = []
        self._build()
        self.duration = travel_time(x0, v0, target, vmax, accel)

    # The phase list reproduces travel_time() piece by piece.
    def _build(self) -> None:
        x, v, a, vmax = self.x0, self.v0, self.accel, self.vmax
        dx = self.target - x
        if abs(v) > EPS:
            s = 1.0 if dx > 0 else -1.0
            u, d = v * s, abs(dx)
            if not (u > 0 and u * u / (2 * a) <= d + EPS):
                t_b = abs(v) / a
                self.phases.append(_Phase(t_b, x, v, -math.copysign(a, v)))
                x, v = stopping_position(x, v, a), 0.0
        self._rest_or_moving_direct(x, v)

    def _rest_or_moving_direct(self, x: float, v: float) -> None:
        a, vmax = self.accel, self.vmax
        dx = self.target - x
        d = abs(dx)
        if d <= EPS and abs(v) <= EPS:
            return
        s = 1.0 if dx > 0 else -1.0
        u = max(0.0, v * s)
        vp = math.sqrt(a * d + u * u / 2.0)
        if vp <= vmax:
            t1 = (vp - u) / a
            self.phases.append(_Phase(t1, x, u * s, a * s))
            x1 = x + s * (u * t1 + 0.5 * a * t1 * t1)
            self.phases.append(_Phase(vp / a, x1, vp * s, -a * s))
            return
        t1 = (vmax - u) / a
        d_acc = (vmax * vmax - u * u) / (2 * a)
        d_dec = vmax * vmax / (2 * a)
        t2 = (d - d_acc - d_dec) / vmax
        self.phases.append(_Phase(t1, x, u * s, a * s))
        x1 = x + s * d_acc
        self.phases.append(_Phase(t2, x1, vmax * s, 0.0))
        self.phases.append(_Phase(vmax / a, x1 + s * vmax * t2, vmax * s, -a * s))

    def distance_until(self, t: float) -> float:
        """Path length covered during the first ``t`` seconds (odometer)."""
        total = 0.0
        for ph in self.phases:
            if t <= 0:
                break
            dt = min(t, ph.duration)
            x1, _ = ph.at(dt)
            total += abs(x1 - ph.x0)   # velocity never changes sign inside a phase
            t -= dt
        return total

    def state_at(self, t: float) -> tuple[float, float]:
        """(position, velocity) ``t`` seconds after the profile started."""
        if t <= 0:
            return self.x0, self.v0
        for ph in self.phases:
            if t <= ph.duration:
                return ph.at(t)
            t -= ph.duration
        return self.target, 0.0
