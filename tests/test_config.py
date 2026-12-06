"""Project settings (everything the contract does not cover) and the combined config."""

from dataclasses import replace

import pytest

from elevator_sim.config import ConfigError, Settings, SimulationConfig, default_config
from elevator_sim.contract import ContractConfig

from .conftest import building, elevator, make_cfg


def test_default_config_is_20_floors_4_cars():
    cfg = default_config()
    assert cfg.num_floors == 20 and len(cfg.elevators) == 4 and cfg.lobby == 0
    assert [e.id for e in cfg.elevators] == ["E1", "E2", "E3", "E4"]


def test_settings_reject_unknown_keys():
    with pytest.raises(ConfigError):
        Settings.from_dict({"dispatcher": {"algorithm": "mci", "turbo": True}})
    with pytest.raises(ConfigError):
        Settings.from_dict({"colour": "red"})
    assert Settings.from_dict({"_comment": "ignored"}) == Settings()


def test_settings_round_trip():
    s = default_config().settings
    assert Settings.from_dict(s.to_dict()) == s


def test_capacity_limited_by_weight():
    c = ContractConfig.from_dict(building(elevators=[elevator("A", persons=20, weight=600)]))
    cfg = make_cfg(c)
    assert cfg.capacity(cfg.elevators[0]) == 8          # 600 kg / 75 kg


def test_validation_of_settings_against_building():
    cfg = default_config()
    with pytest.raises(ConfigError):
        cfg.with_overrides(dispatcher=replace(cfg.dispatcher, algorithm="telepathy"))
    with pytest.raises(ConfigError):
        cfg.with_overrides(traffic=replace(cfg.traffic, floor_weights={99: 1.0}))
    with pytest.raises(ConfigError):
        cfg.with_overrides(remote=replace(cfg.remote, transport="pigeon"))


def test_too_many_elevators():
    c = ContractConfig.from_dict(building(elevators=[elevator(f"E{i}") for i in range(17)]))
    with pytest.raises(ConfigError):
        SimulationConfig(c, default_config().settings).validate()


def test_with_seed_changes_only_the_seed():
    cfg = default_config()
    c2 = cfg.with_seed(7)
    assert c2.seed == 7 and c2.building == cfg.building and c2.settings == cfg.settings
