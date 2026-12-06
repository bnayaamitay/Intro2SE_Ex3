import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from elevator_sim.kinematics import (MotionProfile, leg_directions, rest_to_rest_time,
                                     stopping_position, travel_time)

VMAX, ACC = 2.5, 1.0


def test_rest_to_rest_short_and_long():
    # short: triangular profile t = 2*sqrt(d/a)
    assert rest_to_rest_time(3.5, VMAX, ACC) == pytest.approx(2 * math.sqrt(3.5))
    # long: reaches vmax; d_full = 6.25 m
    assert rest_to_rest_time(35.0, VMAX, ACC) == pytest.approx(5.0 + (35 - 6.25) / 2.5)
    assert rest_to_rest_time(0.0, VMAX, ACC) == 0.0
    assert rest_to_rest_time(-7.0, VMAX, ACC) == rest_to_rest_time(7.0, VMAX, ACC)


def test_travel_from_rest_equals_rest_to_rest():
    assert travel_time(3.5, 0.0, 17.5, VMAX, ACC) == rest_to_rest_time(14.0, VMAX, ACC)


def test_moving_towards_target_is_faster_than_from_rest():
    assert travel_time(0.0, 2.0, 35.0, VMAX, ACC) < rest_to_rest_time(35.0, VMAX, ACC)


def test_overshoot_requires_brake_and_return():
    # moving up at 2.5 m/s, target 1 m above: cannot stop (needs 3.125 m)
    t = travel_time(0.0, 2.5, 1.0, VMAX, ACC)
    x_stop = stopping_position(0.0, 2.5, ACC)
    assert x_stop == pytest.approx(3.125)
    assert t == pytest.approx(2.5 + rest_to_rest_time(3.125 - 1.0, VMAX, ACC))
    assert leg_directions(0.0, 2.5, 1.0, ACC) == (1, -1)


def test_leg_directions():
    assert leg_directions(0, 0, 10, ACC) == (1,)
    assert leg_directions(10, 0, 0, ACC) == (-1,)
    assert leg_directions(5, 0, 5, ACC) == ()
    assert leg_directions(0, -1.0, 10, ACC) == (-1, 1)


finite = st.floats(min_value=0, max_value=70, allow_nan=False)
speed = st.floats(min_value=-VMAX, max_value=VMAX, allow_nan=False)


@settings(max_examples=300, deadline=None)
@given(x0=finite, v0=speed, target=finite)
def test_profile_reaches_target_at_rest_within_limits(x0, v0, target):
    prof = MotionProfile(x0, v0, target, VMAX, ACC)
    assert prof.duration == pytest.approx(sum(p.duration for p in prof.phases), abs=1e-6)
    x_end, v_end = prof.phases[-1].at(prof.phases[-1].duration) if prof.phases else (x0, v0)
    assert x_end == pytest.approx(target, abs=1e-6)
    assert v_end == pytest.approx(0.0, abs=1e-6)
    # continuity, speed limit, path length >= displacement
    t, prev = 0.0, prof.state_at(0)
    while t < prof.duration:
        t += prof.duration / 50
        x, v = prof.state_at(t)
        assert abs(v) <= VMAX + 1e-6
        assert abs(x - prev[0]) <= VMAX * prof.duration / 50 + 1e-6
        prev = (x, v)
    assert prof.distance_until(prof.duration) >= abs(target - x0) - 1e-6
    assert prof.state_at(prof.duration + 1) == (target, 0.0)


@settings(max_examples=200, deadline=None)
@given(x0=finite, v0=speed, target=finite)
def test_travel_time_is_nonnegative_and_finite(x0, v0, target):
    t = travel_time(x0, v0, target, VMAX, ACC)
    assert t >= 0 and math.isfinite(t)
