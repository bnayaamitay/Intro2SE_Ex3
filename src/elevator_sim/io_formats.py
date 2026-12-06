"""CSV formats.

Input — time-based request list (``data/*.csv``)::

    time,src,target
    3.27,0,13

Output — the same columns plus the allocation, and one STOP line per stop::

    time,src,target,elevator,event,request_id,boarded,alighted,wait_s,journey_s
    3.27,0,13,B,REQUEST,0,,,11.40,38.65
    14.67,0,0,B,STOP,,0,,,

For STOP lines ``src`` = ``target`` = the stop floor; ``boarded``/``alighted`` hold
space-separated request ids.  Lines are sorted by time (REQUEST before STOP on ties).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable, Sequence

from .model import Request, car_letter
from .simulator import SimulationResult

REQUEST_HEADER = ["time", "src", "target"]
OUTPUT_HEADER = ["time", "src", "target", "elevator", "event", "request_id",
                 "boarded", "alighted", "wait_s", "journey_s"]


def write_requests(path: str | Path, requests: Iterable[Request]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REQUEST_HEADER)
        for r in requests:
            w.writerow([f"{r.time:.2f}", r.src, r.target])


def read_requests(path: str | Path, num_floors: int | None = None) -> list[Request]:
    out: list[Request] = []
    with Path(path).open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or [h.strip() for h in reader.fieldnames[:3]] != REQUEST_HEADER:
            raise ValueError(f"{path}: header must start with {','.join(REQUEST_HEADER)}")
        for line, row in enumerate(reader, start=2):
            try:
                r = Request(float(row["time"]), int(row["src"]), int(row["target"]))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{line}: {exc}") from exc
            if num_floors is not None and not (0 <= r.src < num_floors and 0 <= r.target < num_floors):
                raise ValueError(f"{path}:{line}: floor out of range 0..{num_floors - 1}")
            out.append(r)
    out.sort()
    return out


def allocation_rows(result: SimulationResult) -> list[list[str]]:
    rows: list[tuple[float, int, list[str]]] = []
    for p in result.passengers:
        rows.append((p.request_time, 0, [
            f"{p.request_time:.2f}", str(p.src), str(p.target),
            car_letter(p.car_id) if p.car_id is not None else "", "REQUEST", str(p.pid), "", "",
            f"{p.wait_time:.2f}" if p.wait_time is not None else "",
            f"{p.journey_time:.2f}" if p.journey_time is not None else ""]))
    for s in result.stops:
        rows.append((s.arrival_time, 1, [
            f"{s.arrival_time:.2f}", str(s.floor), str(s.floor), car_letter(s.car_id), "STOP", "",
            " ".join(map(str, s.boarded)), " ".join(map(str, s.alighted)), "", ""]))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows]


def write_allocation(path: str | Path, result: SimulationResult) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(OUTPUT_HEADER)
        w.writerows(allocation_rows(result))


def read_allocation(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != OUTPUT_HEADER:
            raise ValueError(f"{path}: unexpected header {reader.fieldnames}")
        return list(reader)


def write_metrics(path: str | Path, result: SimulationResult, extra: dict | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"algorithm": result.algorithm, "completed": result.completed,
            **result.metrics.to_dict(), **(extra or {})}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def requests_from_rows(rows: Sequence[dict[str, str]]) -> list[Request]:
    """Recover the original request list from an allocation file (round-trip check)."""
    return sorted(Request(float(r["time"]), int(r["src"]), int(r["target"]))
                  for r in rows if r["event"] == "REQUEST")
