"""Simulation configuration: typed, validated view of ``config/simulation.json``.

Every section of the JSON maps to one frozen dataclass.  ``SimulationConfig.load``
reads a file, ``SimulationConfig.from_dict`` builds from a dict (unknown keys are
rejected so typos are caught early) and ``validate`` enforces physical sanity.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Mapping


class ConfigError(ValueError):
    """Raised when the simulation JSON is malformed or physically impossible."""


@dataclass(frozen=True)
class BuildingConfig:
    name: str = "Tower A"
    num_floors: int = 20
    lobby_floor: int = 0
    floor_height_m: float = 3.5


@dataclass(frozen=True)
class ElevatorConfig:
    count: int = 4
    capacity_persons: int = 13
    rated_load_kg: float = 1000.0
    max_speed_mps: float = 2.5
    acceleration_mps2: float = 1.0
    door_open_time_s: float = 2.0
    door_close_time_s: float = 2.5
    boarding_time_s: float = 1.0
    alighting_time_s: float = 1.0
    min_dwell_time_s: float = 2.0
    initial_floors: tuple[int, ...] | None = None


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
    seed: int = 42
    duration_s: float = 3600.0
    preset: str | None = None
    floor_weights: tuple[float, ...] | None = None
    phases: tuple[TrafficPhase, ...] = ()


@dataclass(frozen=True)
class ObjectiveConfig:
    wait_weight: float = 1.0
    ride_weight: float = 1.0
    fairness_threshold_s: float = 60.0
    fairness_weight: float = 0.05
    route_end_weight: float = 0.5


@dataclass(frozen=True)
class ConstraintConfig:
    monotone_ride: bool = False


@dataclass(frozen=True)
class ParkingConfig:
    enabled: bool = True
    idle_delay_s: float = 3.0
    demand_window_s: float = 600.0
    lobby_prior_weight: float = 1.0


@dataclass(frozen=True)
class DispatcherConfig:
    algorithm: str = "mci"
    objective: ObjectiveConfig = field(default_factory=ObjectiveConfig)
    constraints: ConstraintConfig = field(default_factory=ConstraintConfig)
    parking: ParkingConfig = field(default_factory=ParkingConfig)


@dataclass(frozen=True)
class SensorConfig:
    position_noise_m: float = 0.005
    speed_noise_mps: float = 0.01
    door_obstruction_probability: float = 0.0
    door_obstruction_delay_s: float = 3.0
    vibration_alarm_rms: float = 0.35


@dataclass(frozen=True)
class SimulationRunConfig:
    drain_timeout_s: float = 1800.0
    gui_tick_ms: int = 40
    gui_default_speed: float = 5.0


@dataclass(frozen=True)
class RemoteConfig:
    transport: str = "none"  # none | tcp | subprocess
    host: str = "192.168.4.1"
    port: int = 5005
    timeout_s: float = 2.0
    native_binary: str = "build/host_dispatcher"


@dataclass(frozen=True)
class OutputConfig:
    allocation_csv: str = "output/allocation.csv"
    metrics_json: str = "output/metrics.json"


ALGORITHMS = ("mci", "greedy", "nearest", "round_robin")
TRANSPORTS = ("none", "tcp", "subprocess")
MIX_KEYS = ("up", "down", "inter")


@dataclass(frozen=True)
class SimulationConfig:
    building: BuildingConfig = field(default_factory=BuildingConfig)
    elevators: ElevatorConfig = field(default_factory=ElevatorConfig)
    passengers: PassengerConfig = field(default_factory=PassengerConfig)
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    dispatcher: DispatcherConfig = field(default_factory=DispatcherConfig)
    sensors: SensorConfig = field(default_factory=SensorConfig)
    simulation: SimulationRunConfig = field(default_factory=SimulationRunConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    schema_version: str = "1.0"
    description: str = ""

    # ------------------------------------------------------------------ I/O
    @classmethod
    def load(cls, path: str | Path) -> "SimulationConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path}: invalid JSON ({exc})") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SimulationConfig":
        data = copy.deepcopy(dict(data))
        _reject_unknown("root", data, {f.name for f in fields(cls)})
        traffic = dict(data.get("traffic", {}))
        _reject_unknown("traffic", traffic, {f.name for f in fields(TrafficConfig)})
        phases = tuple(_build(TrafficPhase, f"traffic.phases[{i}]", p)
                       for i, p in enumerate(traffic.pop("phases", []) or []))
        if traffic.get("floor_weights") is not None:
            traffic["floor_weights"] = tuple(float(w) for w in traffic["floor_weights"])
        disp = dict(data.get("dispatcher", {}))
        _reject_unknown("dispatcher", disp, {f.name for f in fields(DispatcherConfig)})
        elev = dict(data.get("elevators", {}))
        if elev.get("initial_floors") is not None:
            elev["initial_floors"] = tuple(int(f) for f in elev["initial_floors"])
        cfg = cls(
            building=_build(BuildingConfig, "building", data.get("building", {})),
            elevators=_build(ElevatorConfig, "elevators", elev),
            passengers=_build(PassengerConfig, "passengers", data.get("passengers", {})),
            traffic=_build(TrafficConfig, "traffic", {**traffic, "phases": phases}),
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
            schema_version=str(data.get("schema_version", "1.0")),
            description=str(data.get("description", "")),
        )
        cfg.validate()
        return cfg

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["traffic"]["phases"] = [dict(p) for p in d["traffic"]["phases"]]
        return d

    def with_overrides(self, **sections: Any) -> "SimulationConfig":
        """Return a copy with whole sections replaced, e.g. ``dispatcher=...``."""
        cfg = replace(self, **sections)
        cfg.validate()
        return cfg

    # ------------------------------------------------------------ helpers
    @property
    def num_floors(self) -> int:
        return self.building.num_floors

    @property
    def initial_floors(self) -> tuple[int, ...]:
        e = self.elevators
        if e.initial_floors is None:
            return tuple(self.building.lobby_floor for _ in range(e.count))
        return e.initial_floors

    # --------------------------------------------------------- validation
    def validate(self) -> None:
        b, e = self.building, self.elevators
        _check(b.num_floors >= 2, "building.num_floors must be >= 2")
        _check(0 <= b.lobby_floor < b.num_floors, "building.lobby_floor out of range")
        _check(b.floor_height_m > 0, "building.floor_height_m must be > 0")
        _check(1 <= e.count <= 16, "elevators.count must be in [1, 16]")
        _check(e.capacity_persons >= 1, "elevators.capacity_persons must be >= 1")
        _check(e.rated_load_kg > 0, "elevators.rated_load_kg must be > 0")
        _check(e.max_speed_mps > 0, "elevators.max_speed_mps must be > 0")
        _check(e.acceleration_mps2 > 0, "elevators.acceleration_mps2 must be > 0")
        for name in ("door_open_time_s", "door_close_time_s", "boarding_time_s",
                     "alighting_time_s", "min_dwell_time_s"):
            _check(getattr(e, name) >= 0, f"elevators.{name} must be >= 0")
        floors = self.initial_floors
        _check(len(floors) == e.count, "elevators.initial_floors length must equal elevators.count")
        _check(all(0 <= f < b.num_floors for f in floors), "elevators.initial_floors out of range")

        t = self.traffic
        _check(t.duration_s >= 0, "traffic.duration_s must be >= 0")
        if t.floor_weights is not None:
            _check(len(t.floor_weights) == b.num_floors, "traffic.floor_weights must have num_floors entries")
            _check(all(w >= 0 for w in t.floor_weights) and sum(t.floor_weights) > 0,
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
        _check(o.route_end_weight >= 0, "route_end_weight must be >= 0")
        _check(d.parking.idle_delay_s >= 0 and d.parking.demand_window_s > 0, "parking params invalid")

        s = self.sensors
        _check(0 <= s.door_obstruction_probability <= 1, "sensors.door_obstruction_probability must be in [0,1]")
        _check(s.position_noise_m >= 0 and s.speed_noise_mps >= 0, "sensor noise must be >= 0")
        _check(self.remote.transport in TRANSPORTS, f"remote.transport must be one of {TRANSPORTS}")
        _check(self.simulation.drain_timeout_s >= 0, "simulation.drain_timeout_s must be >= 0")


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
    """Load the repository's default JSON (falls back to dataclass defaults)."""
    path = Path(__file__).resolve().parents[2] / "config" / "simulation.json"
    if path.exists():
        return SimulationConfig.load(path)
    return SimulationConfig()
