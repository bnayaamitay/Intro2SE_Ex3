"""CSV/JSON files exactly as defined by the class contract.

``requests.csv`` (contract section 11)::

    request_id,time_s,src,dst
    R0001,3.10,0,7

``output.csv`` (contract section 12) - one row per passenger per event::

    request_id,time_s,src,dst,elevator_id,event,floor
    R0001,3.10,0,7,E1,ASSIGN,0
    R0001,5.10,0,7,E1,PICKUP,0
    R0001,22.22,0,7,E1,DROPOFF,7

A ``STOP`` row is added for every door-open exchange of a car stop.  Passengers who board
after the doors finished opening (a call made during the dwell) get their own ``STOP`` row
at their boarding time, so every PICKUP/DROPOFF matches a STOP row (same car, floor, time)
and no STOP row names a request before its ASSIGN::

    R0001;R0004,22.22,7,7,E1,STOP,7

Its ``request_id`` lists the requests boarding or leaving there (``;``-separated, ``-`` if
none), ``src`` and ``dst`` repeat the floor.

Rows are sorted by time; ties keep the order ASSIGN < PICKUP < DROPOFF < STOP and then
request_id.  Request ids are zero-padded so text order equals numeric order.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable, Sequence, TextIO

from .contract import ContractError, Request
from .simulator import OutputEvent, SimulationResult

REQUEST_HEADER = ["request_id", "time_s", "src", "dst"]
OUTPUT_HEADER = ["request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"]
EVENT_ORDER = {"ASSIGN": 0, "PICKUP": 1, "DROPOFF": 2, "STOP": 3}


def write_requests(path: str | Path, requests: Iterable[Request]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(requests, key=lambda r: (r.time_s, r.request_id))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REQUEST_HEADER)
        for r in rows:
            w.writerow([r.request_id, f"{r.time_s:.2f}", r.src, r.dst])


def read_requests(path: str | Path, floors: Sequence[int] | None = None) -> list[Request]:
    """Read and validate a contract ``requests.csv`` file."""
    with Path(path).open(newline="", encoding="utf-8") as f:
        return parse_requests(f, str(path), floors)


def parse_requests(f: TextIO, name: str, floors: Sequence[int] | None = None) -> list[Request]:
    """Validate contract request rows from an open text stream; ``name`` prefixes error messages."""
    out: list[Request] = []
    seen: set[str] = set()
    reader = csv.DictReader(f)
    if reader.fieldnames != REQUEST_HEADER:
        raise ContractError(f"{name}: header must be exactly {','.join(REQUEST_HEADER)}")
    for line, row in enumerate(reader, start=2):
        try:
            r = _request_of(row)
        except ValueError as exc:
            raise ContractError(f"{name}:{line}: {exc}") from exc
        if r.request_id in seen:
            raise ContractError(f"{name}:{line}: duplicate request_id {r.request_id}")
        seen.add(r.request_id)
        if floors is not None and (r.src not in floors or r.dst not in floors):
            raise ContractError(f"{name}:{line}: floor outside the building")
        if out and (r.time_s, r.request_id) < (out[-1].time_s, out[-1].request_id):
            raise ContractError(f"{name}:{line}: rows must be sorted by time_s, then request_id")
        out.append(r)
    return out


def _number(row: dict, column: str, kind: type, wanted: str):
    text = (row[column] or "").strip()
    try:
        return kind(text)
    except ValueError:
        raise ContractError(f"{column} must be {wanted}, not {text!r}") from None


def _request_of(row: dict) -> Request:
    """One CSV row as a ``Request``; errors name the column and what it needs."""
    time_s = _number(row, "time_s", float, "a number of seconds")
    src = _number(row, "src", int, "a whole floor number")
    dst = _number(row, "dst", int, "a whole floor number")
    request_id = (row["request_id"] or "").strip()
    if src == dst:
        raise ContractError(f"{request_id}: src and dst are both floor {src}; they must be different floors")
    return Request(time_s, request_id, src, dst)


def output_rows(events: Sequence[OutputEvent]) -> list[OutputEvent]:
    return sorted(events, key=lambda e: (round(e.time_s, 6), EVENT_ORDER[e.event], e.request_id))


def stop_events(result: SimulationResult) -> list[OutputEvent]:
    """One ``STOP`` row per door-open exchange, listing the requests served in it."""
    ids = {p.pid: p.request_id for p in result.passengers}
    names = result.elevator_ids
    out = []
    for st in result.stops:
        for t, boarded, alighted in st.exchanges:
            served = dict.fromkeys(ids[pid] for pid in (*boarded, *alighted))
            out.append(OutputEvent(";".join(served) or "-", t, st.floor, st.floor,
                                   names[st.car_id], "STOP", st.floor))
    return out


def write_output(path: str | Path, result: SimulationResult) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(OUTPUT_HEADER)
        for e in output_rows([*result.events, *stop_events(result)]):
            w.writerow([e.request_id, f"{e.time_s:.2f}", e.src, e.dst, e.elevator_id, e.event, e.floor])


def read_output(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != OUTPUT_HEADER:
            raise ContractError(f"{path}: unexpected header {reader.fieldnames}")
        return list(reader)


def metrics_from_output(rows: Sequence[dict[str, str]]) -> dict[str, float]:
    """Contract section 12 metrics computed from the file alone."""
    t: dict[str, dict[str, float]] = {}
    for r in rows:
        if r["event"] == "STOP":
            continue
        t.setdefault(r["request_id"], {})[r["event"]] = float(r["time_s"])
    done = [v for v in t.values() if {"ASSIGN", "PICKUP", "DROPOFF"} <= set(v)]
    if not done:
        return {"requests": len(t), "completed": 0}
    n = len(done)
    return {"requests": len(t), "completed": n,
            "wait_avg": sum(v["PICKUP"] - v["ASSIGN"] for v in done) / n,
            "ride_avg": sum(v["DROPOFF"] - v["PICKUP"] for v in done) / n,
            "total_avg": sum(v["DROPOFF"] - v["ASSIGN"] for v in done) / n}


def write_metrics(path: str | Path, result: SimulationResult, extra: dict | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"algorithm": result.algorithm, "completed": result.completed,
            **result.metrics.to_dict(), **(extra or {})}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def requests_from_output(rows: Sequence[dict[str, str]]) -> list[Request]:
    """Recover the request list from an output file (same leading columns)."""
    return sorted((Request(float(r["time_s"]), r["request_id"], int(r["src"]), int(r["dst"]))
                   for r in rows if r["event"] == "ASSIGN"), key=lambda r: (r.time_s, r.request_id))
