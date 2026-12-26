"""Simulation configuration = class contract (building + seed) + project settings.

* ``config/building.json`` - the shared contract file (``contract.ContractConfig``).
* ``config/settings.json`` - everything the contract does not cover: traffic generator,
  objective weights, parking, sensors, GUI, ESP32 link, output paths.

``SimulationConfig`` combines both and exposes convenient read-only views.
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Mapping

from .contract import BuildingSpec, ContractConfig, ContractError, ElevatorSpec

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUILDING = ROOT / "config" / "building.json"
DEFAULT_SETTINGS = ROOT / "config" / "settings.json"


class ConfigError(ValueError):
    """Raised when the settings JSON is malformed or inconsistent with the building."""


@dataclass(frozen=True)
class PassengerConfig:
    mean_weight_kg: float = 75.0
    weight_stddev_kg: float = 12.0


@dataclass(frozen=True)
class TrafficPhase:
    name: str
    start_s: float
    end_s: float
    rate_per_min: float
    mix: Mapping[str, float]


@dataclass(frozen=True)
class TrafficConfig:
    duration_s: float = 3600.0
    preset: str | None = None
    floor_weights: Mapping[int, float] | None = None   # floor -> relative weight
    phases: tuple[TrafficPhase, ...] = ()


@dataclass(frozen=True)
class ObjectiveConfig:
    wait_weight: float = 1.0
    ride_weight: float = 1.0
    fairness_threshold_s: float = 60.0
    fairness_weight: float = 0.05
    route_end_weight: float = 0.1         # look-ahead: cost per second until the route ends ...
    route_end_load_weight: float = 0.2    # ... plus this much per (call per minute per car)


@dataclass(frozen=True)
class ConstraintConfig:
    monotone_ride: bool = False


@dataclass(frozen=True)
class ParkingConfig:
    enabled: bool = True
    idle_delay_s: float = 0.0
    demand_window_s: float = 600.0
    lobby_prior_weight: float = 1.0
    uniform_prior_weight: float = 0.2     # prior demand at every floor, in calls
    unavailable_prob: float = 0.3         # chance that the nearest car cannot take the next call
    busy_weight: float = 0.5              # share of a busy car's remaining work that counts as delay
    min_gain_s: float = 0.2               # move only if the expected response time drops by more


@dataclass(frozen=True)
class DispatcherConfig:
    algorithm: str = "mci"
    objective: ObjectiveConfig = field(default_factory=ObjectiveConfig)
    constraints: ConstraintConfig = field(default_factory=ConstraintConfig)
    parking: ParkingConfig = field(default_factory=ParkingConfig)


@dataclass(frozen=True)
class SensorConfig:
    position_noise_floors: float = 0.002
    speed_noise: float = 0.003
    door_obstruction_probability: float = 0.0
    door_obstruction_delay_s: float = 3.0
    vibration_alarm_rms: float = 0.35


@dataclass(frozen=True)
class SimulationRunConfig:
    drain_timeout_s: float = 1800.0
    gui_tick_ms: int = 33
    gui_default_speed: float = 4.0


@dataclass(frozen=True)
class RemoteConfig:
    transport: str = "none"  # none | tcp | subprocess
    host: str = "192.168.4.1"
    port: int = 5005
    timeout_s: float = 3.0
    native_binary: str = "build/host_dispatcher"


@dataclass(frozen=True)
class OutputConfig:
    requests_csv: str = "data/requests.csv"
    output_csv: str = "output/output.csv"
    metrics_json: str = "output/metrics.json"


ALGORITHMS = ("mci", "greedy", "nearest", "round_robin")
TRANSPORTS = ("none", "tcp", "subprocess")
MIX_KEYS = ("up", "down", "inter")


@dataclass(frozen=True)
class Settings:
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    passengers: PassengerConfig = field(default_factory=PassengerConfig)
    dispatcher: DispatcherConfig = field(default_factory=DispatcherConfig)
    sensors: SensorConfig = field(default_factory=SensorConfig)
    simulation: SimulationRunConfig = field(default_factory=SimulationRunConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)
    output: OutputConfig = field(default_factory=OutputConfig)

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path}: invalid JSON ({exc})") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Settings":
        data = {k: v for k, v in copy.deepcopy(dict(data)).items() if not k.startswith("_")}
        _reject_unknown("settings", data, {f.name for f in fields(cls)})
        traffic = dict(data.get("traffic", {}))
        _reject_unknown("traffic", traffic, {f.name for f in fields(TrafficConfig)})
        phases = tuple(_build(TrafficPhase, f"traffic.phases[{i}]", p)
                       for i, p in enumerate(traffic.pop("phases", []) or []))
        fw = traffic.get("floor_weights")
        if fw is not None:
            if not isinstance(fw, Mapping):
                raise ConfigError("traffic.floor_weights must be an object {floor: weight}")
            traffic["floor_weights"] = {int(k): float(v) for k, v in fw.items()}
        disp = dict(data.get("dispatcher", {}))
        _reject_unknown("dispatcher", disp, {f.name for f in fields(DispatcherConfig)})
        return cls(
            traffic=_build(TrafficConfig, "traffic", {**traffic, "phases": phases}),
            passengers=_build(PassengerConfig, "passengers", data.get("passengers", {})),
            dispatcher=DispatcherConfig(
                algorithm=disp.get("algorithm", "mci"),
                objective=_build(ObjectiveConfig, "dispatcher.objective", disp.get("objective", {})),
                constraints=_build(ConstraintConfig, "dispatcher.constraints", disp.get("constraints", {})),
                parking=_build(ParkingConfig, "dispatcher.parking", disp.get("parking", {})),
            ),
            sensors=_build(SensorConfig, "sensors", data.get("sensors", {})),
            simulation=_build(SimulationRunConfig, "simulation", data.get("simulation", {})),
            remote=_build(RemoteConfig, "remote", data.get("remote", {})),
            output=_build(OutputConfig, "output", data.get("output", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["traffic"]["phases"] = [dict(p) for p in d["traffic"]["phases"]]
        if d["traffic"]["floor_weights"] is not None:
            d["traffic"]["floor_weights"] = {str(k): v for k, v in d["traffic"]["floor_weights"].items()}
        return d


@dataclass(frozen=True)
class SimulationConfig:
    contract: ContractConfig
    settings: Settings = field(default_factory=Settings)

    # ------------------------------------------------------------------ I/O
    @classmethod
    def load(cls, building: str | Path | None = None, settings: str | Path | None = None) -> "SimulationConfig":
        b = ContractConfig.load(building or DEFAULT_BUILDING)
        s = Settings.load(settings) if settings else (
            Settings.load(DEFAULT_SETTINGS) if DEFAULT_SETTINGS.exists() else Settings())
        cfg = cls(b, s)
        cfg.validate()
        return cfg

    def with_overrides(self, contract: ContractConfig | None = None, **sections: Any) -> "SimulationConfig":
        """Copy with the contract and/or whole settings sections replaced."""
        cfg = SimulationConfig(contract or self.contract, replace(self.settings, **sections))
        cfg.validate()
        return cfg

    def with_seed(self, seed: int) -> "SimulationConfig":
        return SimulationConfig(replace(self.contract, seed=seed), self.settings)

    # ------------------------------------------------------------- views
    @property
    def seed(self) -> int:
        return self.contract.seed

    @property
    def building(self) -> BuildingSpec:
        return self.contract.building

    @property
    def elevators(self) -> tuple[ElevatorSpec, ...]:
        return self.contract.building.elevators

    @property
    def floors(self) -> tuple[int, ...]:
        return self.contract.building.floors

    @property
    def lobby(self) -> int:
        return self.contract.building.lobby_floor

    @property
    def num_floors(self) -> int:
        return len(self.floors)

    def capacity(self, e: ElevatorSpec) -> int:
        """Persons of average weight the car can hold: limited by max_persons and by max weight."""
        by_weight = int(e.max_weight_kg // self.passengers.mean_weight_kg)
        return max(1, min(e.max_persons, by_weight))

    def safe_capacity(self, e: ElevatorSpec) -> int:
        """Persons to plan for: ``n`` people stay below max weight with about 98 % probability.

        Their total weight is about n*m with standard deviation 0.16*m*sqrt(n); two deviations are kept free."""
        mean = self.passengers.mean_weight_kg
        n = e.max_persons
        while n > 1 and n * mean + 0.32 * mean * math.sqrt(n) > e.max_weight_kg:
            n -= 1
        return n

    traffic = property(lambda self: self.settings.traffic)
    passengers = property(lambda self: self.settings.passengers)
    dispatcher = property(lambda self: self.settings.dispatcher)
    sensors = property(lambda self: self.settings.sensors)
    simulation = property(lambda self: self.settings.simulation)
    remote = property(lambda self: self.settings.remote)
    output = property(lambda self: self.settings.output)

    # --------------------------------------------------------- validation
    def validate(self) -> None:
        floors = set(self.floors)
        t = self.traffic
        _check(t.duration_s >= 0, "traffic.duration_s must be >= 0")
        if t.floor_weights is not None:
            _check(set(t.floor_weights) <= floors, "traffic.floor_weights has floors outside the building")
            _check(all(w >= 0 for w in t.floor_weights.values()) and sum(t.floor_weights.values()) > 0,
                   "traffic.floor_weights must be non-negative with a positive sum")
        for i, p in enumerate(t.phases):
            _check(0 <= p.start_s < p.end_s, f"traffic.phases[{i}]: need 0 <= start_s < end_s")
            _check(p.rate_per_min >= 0, f"traffic.phases[{i}].rate_per_min must be >= 0")
            _check(set(p.mix) <= set(MIX_KEYS), f"traffic.phases[{i}].mix keys must be in {MIX_KEYS}")
            _check(all(v >= 0 for v in p.mix.values()) and sum(p.mix.values()) > 0,
                   f"traffic.phases[{i}].mix must be non-negative with a positive sum")
        d = self.dispatcher
        _check(d.algorithm in ALGORITHMS, f"dispatcher.algorithm must be one of {ALGORITHMS}")
        o = d.objective
        _check(o.wait_weight >= 0 and o.ride_weight >= 0, "objective weights must be >= 0")
        _check(o.fairness_weight >= 0 and o.fairness_threshold_s >= 0, "fairness params must be >= 0")
        _check(o.route_end_weight >= 0 and o.route_end_load_weight >= 0, "route_end weights must be >= 0")
        k = d.parking
        _check(k.idle_delay_s >= 0 and k.demand_window_s > 0, "parking params invalid")
        _check(k.lobby_prior_weight >= 0 and k.uniform_prior_weight >= 0, "parking prior weights must be >= 0")
        _check(0 <= k.unavailable_prob < 1, "parking.unavailable_prob must be in [0,1)")
        _check(k.busy_weight >= 0 and k.min_gain_s >= 0, "parking.busy_weight and min_gain_s must be >= 0")
        s = self.sensors
        _check(0 <= s.door_obstruction_probability <= 1, "sensors.door_obstruction_probability must be in [0,1]")
        _check(s.position_noise_floors >= 0 and s.speed_noise >= 0, "sensor noise must be >= 0")
        _check(self.remote.transport in TRANSPORTS, f"remote.transport must be one of {TRANSPORTS}")
        _check(self.simulation.drain_timeout_s >= 0, "simulation.drain_timeout_s must be >= 0")
        _check(self.passengers.mean_weight_kg > 0, "passengers.mean_weight_kg must be > 0")
        _check(len(self.elevators) <= 16, "at most 16 elevators are supported")


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise ConfigError(msg)


def _reject_unknown(section: str, data: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(f"{section}: unknown key(s) {sorted(unknown)}")


def _build(cls, section: str, data: Mapping[str, Any]):
    if not isinstance(data, Mapping):
        raise ConfigError(f"{section} must be an object")
    _reject_unknown(section, data, {f.name for f in fields(cls)})
    try:
        return cls(**data)
    except TypeError as exc:
        raise ConfigError(f"{section}: {exc}") from exc


def default_config() -> SimulationConfig:
    """The repository's ``config/building.json`` + ``config/settings.json``."""
    return SimulationConfig.load()


__all__ = ["SimulationConfig", "Settings", "ConfigError", "ContractError", "default_config",
           "TrafficPhase", "TrafficConfig", "DispatcherConfig", "ObjectiveConfig", "ParkingConfig",
           "ConstraintConfig", "SensorConfig"]
