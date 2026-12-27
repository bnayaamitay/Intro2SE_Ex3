"""Contract CSV files, the request generator, traffic analysis and parking."""

import csv
import json
from pathlib import Path

import pytest

from elevator_sim.config import SimulationConfig
from elevator_sim.contract import ContractError
from elevator_sim.dispatch.traffic import ParkingPolicy, TrafficAnalyzer
from elevator_sim.generator import PRESETS, RequestGenerator, with_preset
from elevator_sim.io_formats import (
    OUTPUT_HEADER,
    REQUEST_HEADER,
    metrics_from_output,
    read_output,
    read_requests,
    requests_from_output,
    write_output,
    write_requests,
)

from .conftest import building, elevator, make_cfg, run_sim


# ----------------------------------------------------------------- CSV files
def test_requests_csv_round_trip(tmp_path, cfg):
    rq = RequestGenerator(with_preset(cfg, "lunch", 600)).generate()
    path = tmp_path / "requests.csv"
    write_requests(path, rq)
    assert path.read_text().splitlines()[0] == ",".join(REQUEST_HEADER)
    assert read_requests(path, cfg.floors) == rq


@pytest.mark.parametrize("body, msg", [
    ("time_s,request_id,src,dst\n", "header"),
    ("request_id,time_s,src,dst\nR1,5.0,0,3\nR2,1.0,0,4\n", "sorted"),
    ("request_id,time_s,src,dst\nR1,1.0,0,3\nR1,2.0,0,4\n", "duplicate"),
    ("request_id,time_s,src,dst\nR1,1.0,0,99\n", "outside"),
    ("request_id,time_s,src,dst\nR1,1.0,4,4\n", "src and dst are both floor 4"),
    ("request_id,time_s,src,dst\nR1,abc,0,4\n", None),
])
def test_requests_csv_violations(tmp_path, cfg, body, msg):
    path = tmp_path / "r.csv"
    path.write_text(body)
    with pytest.raises(ContractError, match=msg):
        read_requests(path, cfg.floors)


def test_output_csv_format_and_metrics(tmp_path, cfg_random):
    c = with_preset(cfg_random, "lunch", 600)
    rq = RequestGenerator(c).generate()
    _, res, _ = run_sim(c, rq)
    path = tmp_path / "output.csv"
    write_output(path, res)
    with path.open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == OUTPUT_HEADER and len(rows) == 1 + 3 * len(rq) + sum(r[5] == "STOP" for r in rows[1:])
    out = read_output(path)
    m = metrics_from_output(out)
    assert m["completed"] == len(rq)
    assert m["wait_avg"] == pytest.approx(res.metrics.wait.mean, abs=0.01)
    assert m["total_avg"] == pytest.approx(res.metrics.journey.mean, abs=0.01)
    assert requests_from_output(out) == rq          # anyone can recover the input
    stops = [r for r in out if r["event"] == "STOP"]
    assert sum(res.metrics.stops_per_car) == len(res.stops)
    assert len(stops) == sum(len(st.exchanges) for st in res.stops) >= len(res.stops)
    assert all(r["floor"] == r["src"] == r["dst"] and r["elevator_id"] for r in stops)
    served = {i for r in stops for i in r["request_id"].split(";")}
    assert {r.request_id for r in rq} <= served


def test_stop_rows_on_reference_data(tmp_path):
    root = Path(__file__).resolve().parents[1]
    cfg = SimulationConfig.load(building=root / "config" / "building.json")
    rq = read_requests(root / "data" / "requests.csv", cfg.floors)
    _, res, _ = run_sim(cfg, rq)
    write_output(tmp_path / "o.csv", res)
    stops = [r for r in read_output(tmp_path / "o.csv") if r["event"] == "STOP"]
    assert sum(res.metrics.stops_per_car) == len(res.stops) == 475       # allocation v2 (447 before)
    assert len(stops) >= 475


# ----------------------------------------------------------------- generator
def test_generator_deterministic_sorted_valid(cfg):
    c = with_preset(cfg, "full_day", 3600)
    a, b = RequestGenerator(c).generate(), RequestGenerator(c).generate()
    assert a == b and len(a) > 100
    assert [(r.time_s, r.request_id) for r in a] == sorted((r.time_s, r.request_id) for r in a)
    assert all(r.src != r.dst and r.src in c.floors and r.dst in c.floors for r in a)
    ids = [r.request_id for r in a]
    assert len(set(ids)) == len(ids) and ids == sorted(ids)      # zero padded


def test_generator_seed_and_presets(cfg):
    base = RequestGenerator(with_preset(cfg, "light", 1800)).generate()
    other = RequestGenerator(with_preset(cfg, "light", 1800, seed=99)).generate()
    heavy = RequestGenerator(with_preset(cfg, "heavy", 1800)).generate()
    assert base != other and len(heavy) > 3 * len(base)
    up = RequestGenerator(with_preset(cfg, "up_peak", 1800)).generate()
    assert sum(r.src == cfg.lobby for r in up) > 0.7 * len(up)
    assert set(PRESETS) >= {"up_peak", "down_peak", "lunch", "interfloor", "light", "heavy", "full_day"}


def test_generator_only_draws_servable_requests():
    cfg = make_cfg(building(elevators=[elevator("A", [0, 1, 2, 3]), elevator("B", [0, 7, 8, 9])],
                            floors={"min": 0, "max": 9}))
    rq = RequestGenerator(with_preset(cfg, "interfloor", 1800)).generate()
    assert rq and all(cfg.building.can_serve(r.src, r.dst) for r in rq)
    assert all(r.src not in (4, 5, 6) and r.dst not in (4, 5, 6) for r in rq)


def test_generator_time_window_and_prefix(cfg):
    rq = RequestGenerator(with_preset(cfg, "lunch", 3600)).generate(600, 1200, prefix="W")
    assert rq and all(600 <= r.time_s < 1200 and r.request_id.startswith("W") for r in rq)


# ------------------------------------------------------------------- traffic
def test_traffic_pattern_detection():
    t = TrafficAnalyzer(range(20), 0, window_s=300)
    for i in range(30):
        t.record(i * 5.0, 0, 5 + i % 10)
    assert t.snapshot(150).pattern == "up-peak"
    t2 = TrafficAnalyzer(range(20), 0, window_s=300)
    for i in range(30):
        t2.record(i * 5.0, 5 + i % 10, 0)
    assert t2.snapshot(150).pattern == "down-peak"
    assert TrafficAnalyzer(range(20), 0).snapshot(10).pattern == "idle"


def test_traffic_window_expires_old_calls():
    t = TrafficAnalyzer(range(20), 0, window_s=60)
    t.record(0, 7, 3)
    assert t.demand(10)[7] > 1
    assert t.demand(100)[7] < 1


def test_parking_spreads_idle_cars(cfg):
    # the policy no longer reads the view: it gets where every other car will be free, and how soon
    pol = ParkingPolicy(TrafficAnalyzer.from_config(cfg), cfg)
    spread = pol.choose(0, 0, [(1, 0, 0.0), (2, 0, 0.0), (3, 0, 0.0)], 0.0)
    assert spread is not None and spread > 0             # four cars at the lobby: spread out
    top = [(1, 19, 0.0), (2, 19, 0.0), (3, 19, 0.0)]
    assert pol.choose(0, 0, top, 0.0) is None            # lobby is covered by car 0


def test_parking_follows_demand_and_served_floors(cfg):
    def choose(c, hot_floor):                            # served floors now come from the building
        traffic = TrafficAnalyzer.from_config(c)
        for i in range(40):
            traffic.record(i, hot_floor, 0)
        return ParkingPolicy(traffic, c).choose(3, 0, [(0, 0, 0.0), (1, 0, 0.0), (2, 0, 0.0)], 40.0)

    floor = choose(cfg, 15)
    assert floor is not None and abs(floor - 15) <= 1
    low_rise = make_cfg(building(elevators=[*(elevator(f"E{i + 1}") for i in range(3)),
                                            elevator("LOW", {"min": 0, "max": 7})]))
    low = choose(low_rise, 7)
    assert low is not None and abs(low - 7) <= 1
    assert choose(low_rise, 15) is None                  # moving closer does not help: it cannot serve floor 15


def test_stop_time_is_door_open_instant(tmp_path):
    """Contract s.12: a STOP row carries the instant the doors open, shared with its events."""
    root = Path(__file__).resolve().parents[1]
    cfg = SimulationConfig.load(building=root / "config" / "building.json")
    rq = read_requests(root / "data" / "requests.csv", cfg.floors)
    _, res, _ = run_sim(cfg, rq)
    write_output(tmp_path / "o.csv", res)
    rows = read_output(tmp_path / "o.csv")
    events = [r for r in rows if r["event"] in ("PICKUP", "DROPOFF")]
    stops_by_car: dict[str, list[tuple[float, str]]] = {}
    for r in rows:
        if r["event"] == "STOP":
            stops_by_car.setdefault(r["elevator_id"], []).append((float(r["time_s"]), r["floor"]))
    stop_keys = {(r["elevator_id"], r["floor"], r["time_s"]) for r in rows if r["event"] == "STOP"}
    for e in events:
        assert (e["elevator_id"], e["floor"], e["time_s"]) in stop_keys


def test_output_self_consistent(tmp_path):
    """Every PICKUP/DROPOFF has a STOP row (same car, floor, time); no STOP precedes its ASSIGN."""
    root = Path(__file__).resolve().parents[1]
    cfg = SimulationConfig.load(building=root / "config" / "building.json")
    rq = read_requests(root / "data" / "requests.csv", cfg.floors)
    _, res, _ = run_sim(cfg, rq)
    write_output(tmp_path / "o.csv", res)
    rows = read_output(tmp_path / "o.csv")
    assigned = {r["request_id"]: float(r["time_s"]) for r in rows if r["event"] == "ASSIGN"}
    stop_keys = set()
    for r in rows:
        if r["event"] == "STOP":
            stop_keys.add((r["elevator_id"], r["floor"], r["time_s"]))
            for rid in r["request_id"].split(";"):
                assert rid == "-" or assigned[rid] <= float(r["time_s"])
    moves = [r for r in rows if r["event"] in ("PICKUP", "DROPOFF")]
    assert moves
    for e in moves:
        assert (e["elevator_id"], e["floor"], e["time_s"]) in stop_keys


def test_stop_rows_validate_against_schema(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    root = Path(__file__).resolve().parents[1]
    schema = json.loads((root / "contract" / "elevator-contract.schema.json").read_text(encoding="utf-8"))
    row_schema = {"$schema": schema["$schema"], **schema["$defs"]["OutputCsvRow"]}
    cfg = SimulationConfig.load(building=root / "config" / "building.json")
    rq = read_requests(root / "data" / "requests.csv", cfg.floors)
    _, res, _ = run_sim(cfg, rq)
    write_output(tmp_path / "o.csv", res)
    rows = read_output(tmp_path / "o.csv")
    for r in [x for x in rows if x["event"] == "STOP"][:5] + rows[:3]:
        jsonschema.validate({"request_id": r["request_id"], "time_s": float(r["time_s"]),
                             "src": int(r["src"]), "dst": int(r["dst"]), "elevator_id": r["elevator_id"],
                             "event": r["event"], "floor": int(r["floor"])}, row_schema)
