"""Encoder/decoder for the PC <-> ESP32 dispatcher line protocol (docs/06_protocol.md).

Floats are sent with ``repr`` (shortest round-trip form) so the firmware receives
the exact same doubles the Python planner sees.
"""

from __future__ import annotations

from dataclasses import dataclass

from .dispatch.planner import MODE_MARGINAL, MODE_SELFISH, MODE_WAIT_ONLY, PlannerParams
from .model import BuildingView, InsertionSpec

MODES = {"mci": MODE_MARGINAL, "round_robin": MODE_MARGINAL,
         "greedy": MODE_SELFISH, "nearest": MODE_WAIT_ONLY}


class ProtocolError(RuntimeError):
    pass


def _f(x: float) -> str:
    return repr(float(x))


def encode_config(prm: PlannerParams, mode: int) -> str:
    vals = [prm.floor_height, prm.vmax, prm.accel, prm.t_open, prm.t_close, prm.t_board,
            prm.t_alight, prm.min_dwell]
    parts = ["CFG", *map(_f, vals), str(prm.capacity),
             *map(_f, [prm.w_wait, prm.w_ride, prm.fair_threshold, prm.fair_weight,
                       prm.w_route_end]),
             "1" if prm.monotone else "0", str(mode)]
    return " ".join(parts)


def encode_request(seq: int, view: BuildingView, pid: int, only_car: int = -1) -> str:
    parts = ["REQ", str(seq), _f(view.now), str(pid), str(only_car), str(len(view.passengers))]
    for p in view.passengers.values():
        parts += [str(p.pid), _f(p.request_time), str(p.src), str(p.target),
                  _f(p.board_time) if p.board_time is not None else "-1"]
    parts.append(str(len(view.cars)))
    for c in view.cars:
        parts += [str(c.car_id), str(int(c.phase)), str(c.floor), _f(c.x), _f(c.v),
                  _f(c.phase_start), _f(c.phase_end) if c.phase_end != float("inf") else "1e300",
                  str(len(c.onboard)), *map(str, c.onboard)]
        stops = [s for s in c.plan if not s.park]
        parts.append(str(len(stops)))
        for s in stops:
            parts += [str(s.floor), str(len(s.pickups)), *map(str, s.pickups),
                      str(len(s.dropoffs)), *map(str, s.dropoffs)]
    return " ".join(parts)


@dataclass(frozen=True)
class RemoteAssignment:
    seq: int
    car_id: int
    spec: InsertionSpec
    score: float
    marginal: float
    board: float
    arrival: float
    evaluations: int
    micros: int


def decode_assignment(line: str) -> RemoteAssignment:
    tok = line.strip().split()
    if not tok:
        raise ProtocolError("empty reply")
    if tok[0] == "ERR":
        raise ProtocolError("dispatcher error: " + " ".join(tok[1:]))
    if tok[0] != "ASSIGN" or len(tok) != 13:
        raise ProtocolError(f"unexpected reply: {line!r}")
    try:
        return RemoteAssignment(
            int(tok[1]), int(tok[2]),
            InsertionSpec(int(tok[3]), tok[4] == "1", int(tok[5]), tok[6] == "1"),
            float(tok[7]), float(tok[8]), float(tok[9]), float(tok[10]), int(tok[11]), int(tok[12]))
    except ValueError as exc:
        raise ProtocolError(f"malformed reply: {line!r}") from exc
