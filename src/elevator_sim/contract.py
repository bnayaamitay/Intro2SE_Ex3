"""The class-wide JSON contract (``contract/CONTRACT.md``): types, parsing and validation.

Everything here follows the contract exactly - no extra keys are accepted or produced.
Messages: ``SimulationConfig`` (seed + building), ``Request``, ``Response``,
``ElevatorState``.  The 8 cross-field rules of section 13 are enforced in code.

Units are the contract's: time in seconds, distances in *floors*, speed in floors/s,
acceleration in floors/s^2, weight in kg.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence


class ContractError(ValueError):
    """A message or file that violates the shared contract."""


BUILDING_TYPES = ("office", "residential", "hotel", "hospital", "mixed")


# ------------------------------------------------------------------ helpers
def _keys(where: str, d: Any, required: Sequence[str], optional: Sequence[str] = ()) -> None:
    if not isinstance(d, Mapping):
        raise ContractError(f"{where}: expected an object")
    missing = [k for k in required if k not in d]
    if missing:
        raise ContractError(f"{where}: missing key(s) {missing}")
    extra = set(d) - set(required) - set(optional)
    if extra:
        raise ContractError(f"{where}: key(s) not allowed by the contract {sorted(extra)}")


def _int(where: str, v: Any, minimum: int | None = None) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ContractError(f"{where}: expected an integer, got {v!r}")
    if minimum is not None and v < minimum:
        raise ContractError(f"{where}: must be >= {minimum}")
    return v


def _num(where: str, v: Any, minimum: float | None = None, exclusive: bool = False) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ContractError(f"{where}: expected a number, got {v!r}")
    if minimum is not None and (v <= minimum if exclusive else v < minimum):
        raise ContractError(f"{where}: must be {'>' if exclusive else '>='} {minimum}")
    return float(v)


def _str(where: str, v: Any, non_empty: bool = False) -> str:
    if not isinstance(v, str) or (non_empty and not v):
        raise ContractError(f"{where}: expected a{' non-empty' if non_empty else ''} string")
    return v


def parse_floors(where: str, v: Any) -> tuple[int, ...]:
    """``Floors``: either ``{"min": a, "max": b}`` or a non-empty array of unique ints."""
    if isinstance(v, Mapping):
        _keys(where, v, ("min", "max"))
        lo, hi = _int(f"{where}.min", v["min"]), _int(f"{where}.max", v["max"])
        if hi < lo:
            raise ContractError(f"{where}: max must be >= min")       # rule 4
        return tuple(range(lo, hi + 1))
    if isinstance(v, list):
        if not v:
            raise ContractError(f"{where}: floor array must not be empty")
        fl = [_int(f"{where}[{i}]", f) for i, f in enumerate(v)]
        if len(set(fl)) != len(fl):
            raise ContractError(f"{where}: duplicate floors")
        return tuple(sorted(fl))
    raise ContractError(f"{where}: Floors must be {{min,max}} or an array")


# -------------------------------------------------------------------- config
@dataclass(frozen=True)
class BoardingTime:
    mean: float
    std: float
    min: float

    def sample(self, z: float) -> float:
        """Normal(mean, std) realised from a standard-normal draw ``z``, clipped at ``min``."""
        return max(self.min, self.mean + self.std * z)


@dataclass(frozen=True)
class ElevatorSpec:
    id: str
    floors: tuple[int, ...]
    initial_floor: int
    max_weight_kg: float
    max_persons: int
    door_open_s: float
    door_close_s: float
    max_speed: float          # floors / s
    acceleration: float       # floors / s^2
    boarding: BoardingTime
    floors_raw: Any = field(default=None, compare=False, repr=False)

    def serves(self, floor: int) -> bool:
        return floor in self.floors

    def to_dict(self) -> dict:
        return {
            "id": self.id, "floors": self.floors_raw if self.floors_raw is not None else list(self.floors),
            "initial_floor": self.initial_floor, "max_weight_kg": self.max_weight_kg,
            "max_persons": self.max_persons, "door_open_s": self.door_open_s,
            "door_close_s": self.door_close_s, "max_speed_floors_per_s": self.max_speed,
            "acceleration_floors_per_s2": self.acceleration,
            "boarding_time_s": {"mean": self.boarding.mean, "std": self.boarding.std, "min": self.boarding.min},
        }


@dataclass(frozen=True)
class BuildingSpec:
    name: str
    floors: tuple[int, ...]
    elevators: tuple[ElevatorSpec, ...]
    address: str | None = None
    metadata: Mapping[str, Any] | None = None
    floors_raw: Any = field(default=None, compare=False, repr=False)

    @property
    def lobby_floor(self) -> int:
        if self.metadata and "lobby_floor" in self.metadata:
            return self.metadata["lobby_floor"]
        return 0 if 0 in self.floors else self.floors[0]

    @property
    def min_floor(self) -> int:
        return self.floors[0]

    @property
    def max_floor(self) -> int:
        return self.floors[-1]

    def elevator_index(self, elevator_id: str) -> int:
        for i, e in enumerate(self.elevators):
            if e.id == elevator_id:
                return i
        raise ContractError(f"unknown elevator id {elevator_id!r}")

    def can_serve(self, src: int, dst: int) -> bool:
        return any(e.serves(src) and e.serves(dst) for e in self.elevators)

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"name": self.name}
        if self.address is not None:
            d["address"] = self.address
        d["floors"] = self.floors_raw if self.floors_raw is not None else list(self.floors)
        if self.metadata is not None:
            d["metadata"] = dict(self.metadata)
        d["elevators"] = [e.to_dict() for e in self.elevators]
        return d


@dataclass(frozen=True)
class ContractConfig:
    """Root of the contract configuration file."""
    seed: int
    building: BuildingSpec

    @classmethod
    def load(cls, path: str | Path) -> "ContractConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ContractError(f"{path}: invalid JSON ({exc})") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, d: Any) -> "ContractConfig":
        _keys("config", d, ("seed", "building"))
        seed = _int("seed", d["seed"])
        b = d["building"]
        _keys("building", b, ("name", "floors", "elevators"), ("address", "metadata"))
        floors = parse_floors("building.floors", b["floors"])
        meta = None
        if "metadata" in b:
            m = b["metadata"]
            _keys("building.metadata", m, (), ("building_type", "lobby_floor", "occupants", "timezone", "notes"))
            if "building_type" in m and m["building_type"] not in BUILDING_TYPES:
                raise ContractError(f"building.metadata.building_type must be one of {BUILDING_TYPES}")
            if "lobby_floor" in m:
                _int("building.metadata.lobby_floor", m["lobby_floor"])
                if m["lobby_floor"] not in floors:
                    raise ContractError("building.metadata.lobby_floor is not a building floor")  # rule 7
            if "occupants" in m:
                _int("building.metadata.occupants", m["occupants"], 0)
            for k in ("timezone", "notes"):
                if k in m:
                    _str(f"building.metadata.{k}", m[k])
            meta = dict(m)
        elevs = b["elevators"]
        if not isinstance(elevs, list) or not elevs:
            raise ContractError("building.elevators: at least one elevator is required")
        specs = tuple(_parse_elevator(f"building.elevators[{i}]", e, floors) for i, e in enumerate(elevs))
        ids = [e.id for e in specs]
        if len(set(ids)) != len(ids):
            raise ContractError("elevator ids must be unique")                     # rule 1
        building = BuildingSpec(
            name=_str("building.name", b["name"], True), floors=floors, elevators=specs,
            address=_str("building.address", b["address"]) if "address" in b else None,
            metadata=meta, floors_raw=b["floors"])
        return cls(seed, building)

    def to_dict(self) -> dict:
        return {"seed": self.seed, "building": self.building.to_dict()}

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def _parse_elevator(where: str, e: Any, building_floors: tuple[int, ...]) -> ElevatorSpec:
    _keys(where, e, ("id", "floors", "initial_floor", "max_weight_kg", "max_persons", "door_open_s",
                     "door_close_s", "max_speed_floors_per_s", "acceleration_floors_per_s2",
                     "boarding_time_s"))
    floors = parse_floors(f"{where}.floors", e["floors"])
    if not set(floors) <= set(building_floors):
        raise ContractError(f"{where}.floors must be a subset of the building floors")   # rule 2
    init = _int(f"{where}.initial_floor", e["initial_floor"])
    if init not in floors:
        raise ContractError(f"{where}.initial_floor must be one of the elevator's floors")  # rule 3
    bt = e["boarding_time_s"]
    _keys(f"{where}.boarding_time_s", bt, ("mean", "std", "min"))
    boarding = BoardingTime(_num(f"{where}.boarding_time_s.mean", bt["mean"], 0, True),
                            _num(f"{where}.boarding_time_s.std", bt["std"], 0),
                            _num(f"{where}.boarding_time_s.min", bt["min"], 0))
    if boarding.min > boarding.mean:
        raise ContractError(f"{where}.boarding_time_s: min must be <= mean")     # rule 5
    return ElevatorSpec(
        id=_str(f"{where}.id", e["id"], True), floors=floors, initial_floor=init,
        max_weight_kg=_num(f"{where}.max_weight_kg", e["max_weight_kg"], 0, True),
        max_persons=_int(f"{where}.max_persons", e["max_persons"], 1),
        door_open_s=_num(f"{where}.door_open_s", e["door_open_s"], 0),
        door_close_s=_num(f"{where}.door_close_s", e["door_close_s"], 0),
        max_speed=_num(f"{where}.max_speed_floors_per_s", e["max_speed_floors_per_s"], 0, True),
        acceleration=_num(f"{where}.acceleration_floors_per_s2", e["acceleration_floors_per_s2"], 0, True),
        boarding=boarding, floors_raw=e["floors"])


# ------------------------------------------------------------------ messages
@dataclass(frozen=True, order=True)
class Request:
    """One destination call (also one row of ``requests.csv``)."""
    time_s: float
    request_id: str
    src: int
    dst: int

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ContractError("request_id must be non-empty")
        if not math.isfinite(self.time_s) or self.time_s < 0:
            raise ContractError(f"{self.request_id}: invalid time_s {self.time_s}")
        if self.src == self.dst:
            raise ContractError(f"{self.request_id}: src == dst ({self.src})")       # rule 6a

    @property
    def direction(self) -> int:
        return 1 if self.dst > self.src else -1

    def to_dict(self) -> dict:
        return {"request_id": self.request_id, "time_s": self.time_s, "src": self.src, "dst": self.dst}

    @classmethod
    def from_dict(cls, d: Any) -> "Request":
        _keys("Request", d, ("request_id", "time_s", "src", "dst"))
        return cls(_num("time_s", d["time_s"], 0), _str("request_id", d["request_id"], True),
                   _int("src", d["src"]), _int("dst", d["dst"]))


@dataclass(frozen=True)
class Response:
    request_id: str
    elevator_id: str

    def to_dict(self) -> dict:
        return {"request_id": self.request_id, "elevator_id": self.elevator_id}

    @classmethod
    def from_dict(cls, d: Any) -> "Response":
        _keys("Response", d, ("request_id", "elevator_id"))
        return cls(_str("request_id", d["request_id"]), _str("elevator_id", d["elevator_id"]))


@dataclass(frozen=True)
class ElevatorState:
    elevator_id: str
    time_s: float
    floor: int
    queue: tuple[int, ...]
    persons: int | None = None
    load_kg: float | None = None

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"elevator_id": self.elevator_id, "time_s": self.time_s,
                             "floor": self.floor, "queue": list(self.queue)}
        if self.persons is not None:
            d["persons"] = self.persons
        if self.load_kg is not None:
            d["load_kg"] = self.load_kg
        return d

    @classmethod
    def from_dict(cls, d: Any) -> "ElevatorState":
        _keys("ElevatorState", d, ("elevator_id", "time_s", "floor", "queue"), ("persons", "load_kg"))
        q = d["queue"]
        if not isinstance(q, list):
            raise ContractError("ElevatorState.queue must be an array")
        return cls(_str("elevator_id", d["elevator_id"]), _num("time_s", d["time_s"], 0),
                   _int("floor", d["floor"]), tuple(_int("queue[]", f) for f in q),
                   _int("persons", d["persons"], 0) if "persons" in d else None,
                   _num("load_kg", d["load_kg"], 0) if "load_kg" in d else None)


def validate_request(req: Request, building: BuildingSpec) -> None:
    """Rule 6: both floors exist and at least one elevator serves both."""
    if req.src not in building.floors or req.dst not in building.floors:
        raise ContractError(f"{req.request_id}: floor outside the building")
    if not building.can_serve(req.src, req.dst):
        raise ContractError(f"{req.request_id}: no elevator serves both {req.src} and {req.dst}")


def validate_response(resp: Response, req: Request, building: BuildingSpec) -> ElevatorSpec:
    """Rule 8: the assigned elevator stops at both src and dst."""
    if resp.request_id != req.request_id:
        raise ContractError(f"response for {resp.request_id}, expected {req.request_id}")
    e = building.elevators[building.elevator_index(resp.elevator_id)]
    if not (e.serves(req.src) and e.serves(req.dst)):
        raise ContractError(f"{resp.elevator_id} does not serve {req.src}->{req.dst}")
    return e


def message_kind(d: Mapping[str, Any]) -> str:
    """Tell contract messages apart by their key sets (the contract has no type field)."""
    keys = set(d)
    if "building" in keys:
        return "config"
    if "dst" in keys:
        return "request"
    if "queue" in keys:
        return "state"
    if keys == {"request_id", "elevator_id"}:
        return "response"
    raise ContractError(f"unrecognised message with keys {sorted(keys)}")
