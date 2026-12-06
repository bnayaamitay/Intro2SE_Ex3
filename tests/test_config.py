import json

import pytest

from elevator_sim.config import ConfigError, SimulationConfig, default_config

from .conftest import ROOT


def test_default_json_loads_and_matches_spec():
    cfg = SimulationConfig.load(ROOT / "config" / "simulation.json")
    assert cfg.num_floors == 20
    assert cfg.elevators.count == 4
    assert cfg.initial_floors == (0, 0, 0, 0)
    assert len(cfg.traffic.phases) == 4
    assert cfg.dispatcher.algorithm == "mci"


def test_round_trip_dict():
    cfg = default_config()
    again = SimulationConfig.from_dict(cfg.to_dict())
    assert again == cfg


def test_missing_sections_use_defaults():
    cfg = SimulationConfig.from_dict({})
    assert cfg.num_floors == 20 and cfg.elevators.count == 4


@pytest.mark.parametrize("patch, msg", [
    ({"building": {"num_floors": 1}}, "num_floors"),
    ({"building": {"lobby_floor": 25}}, "lobby_floor"),
    ({"elevators": {"count": 0}}, "count"),
    ({"elevators": {"max_speed_mps": 0}}, "max_speed"),
    ({"elevators": {"door_open_time_s": -1}}, "door_open_time_s"),
    ({"elevators": {"count": 2, "initial_floors": [0]}}, "initial_floors"),
    ({"elevators": {"initial_floors": [0, 0, 0, 99]}}, "initial_floors"),
    ({"dispatcher": {"algorithm": "magic"}}, "algorithm"),
    ({"sensors": {"door_obstruction_probability": 2}}, "obstruction"),
    ({"remote": {"transport": "carrier-pigeon"}}, "transport"),
    ({"traffic": {"phases": [{"name": "x", "start_s": 10, "end_s": 5, "rate_per_min": 1,
                              "mix": {"up": 1}}]}}, "start_s"),
    ({"traffic": {"phases": [{"name": "x", "start_s": 0, "end_s": 5, "rate_per_min": 1,
                              "mix": {"sideways": 1}}]}}, "mix"),
    ({"traffic": {"floor_weights": [1, 2]}}, "floor_weights"),
])
def test_invalid_values_rejected(patch, msg):
    with pytest.raises(ConfigError, match=msg):
        SimulationConfig.from_dict(patch)


@pytest.mark.parametrize("patch", [
    {"bulding": {}},
    {"building": {"floors": 20}},
    {"dispatcher": {"objective": {"speed": 1}}},
])
def test_unknown_keys_rejected(patch):
    with pytest.raises(ConfigError, match="unknown"):
        SimulationConfig.from_dict(patch)


def test_invalid_json_file(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not json")
    with pytest.raises(ConfigError, match="invalid JSON"):
        SimulationConfig.load(p)


def test_json_file_is_valid_json_with_all_sections():
    data = json.loads((ROOT / "config" / "simulation.json").read_text())
    for section in ("building", "elevators", "passengers", "traffic", "dispatcher", "sensors",
                    "simulation", "remote", "output"):
        assert section in data
