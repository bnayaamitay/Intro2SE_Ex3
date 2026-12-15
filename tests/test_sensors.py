"""Cabin sensors: door obstruction, vibration alarm and the totals in metrics."""

import json
from dataclasses import replace

from elevator_sim.io_formats import write_metrics

from .conftest import building, elevator, make_cfg, reqs, run_sim


def _cfg(**sensor_kw):
    cfg = make_cfg(building(elevators=[elevator("E1", mean=1.0)]), std=0.0)
    return cfg.with_overrides(sensors=replace(cfg.sensors, **sensor_kw))


def test_door_obstruction_delays_closing_and_is_counted(tmp_path):
    rq = reqs((0.0, 0, 3), (60.0, 3, 0))
    _, clear, _ = run_sim(_cfg(door_obstruction_probability=0.0), rq)
    _, blocked, _ = run_sim(_cfg(door_obstruction_probability=1.0, door_obstruction_delay_s=3.0), rq)
    assert clear.metrics.door_obstructions == 0
    assert blocked.metrics.door_obstructions == sum(blocked.metrics.stops_per_car)
    assert blocked.metrics.sensor_alarms["DOOR_OBSTRUCTED"] == blocked.metrics.door_obstructions
    assert blocked.metrics.journey.mean > clear.metrics.journey.mean
    path = tmp_path / "metrics.json"
    write_metrics(path, blocked)
    data = json.loads(path.read_text())
    assert data["door_obstructions"] == blocked.metrics.door_obstructions
    assert data["sensor_alarms"]["DOOR_OBSTRUCTED"] > 0


def test_vibration_alarm_triggers_above_threshold_only():
    rq = reqs((0.0, 0, 10))
    _, quiet, _ = run_sim(_cfg(), rq)
    _, shaky, _ = run_sim(_cfg(vibration_alarm_rms=0.0), rq)
    assert "VIBRATION" not in quiet.metrics.sensor_alarms
    assert shaky.metrics.sensor_alarms["VIBRATION"] >= 1


def test_sensor_telemetry_does_not_change_physics():
    rq = reqs((0.0, 0, 10), (5.0, 4, 0))
    _, a, _ = run_sim(_cfg(), rq)
    _, b, _ = run_sim(_cfg(vibration_alarm_rms=0.0), rq)
    assert a.metrics.journey == b.metrics.journey
