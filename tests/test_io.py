import pytest

from elevator_sim.generator import RequestGenerator
from elevator_sim.io_formats import (OUTPUT_HEADER, read_allocation, read_requests, requests_from_rows,
                                     write_allocation, write_metrics, write_requests)
from elevator_sim.model import Request

from .conftest import run_sim


def test_request_csv_round_trip(tmp_path, cfg):
    reqs = RequestGenerator(cfg).generate(0, 600)
    p = tmp_path / "r.csv"
    write_requests(p, reqs)
    assert p.read_text().splitlines()[0] == "time,src,target"
    assert read_requests(p, cfg.num_floors) == reqs


@pytest.mark.parametrize("content, msg", [
    ("t,s,d\n1,0,3\n", "header"),
    ("time,src,target\n1,0,0\n", "src == target"),
    ("time,src,target\nabc,0,3\n", "could not convert"),
    ("time,src,target\n1,0,33\n", "out of range"),
    ("time,src,target\n-5,0,3\n", "invalid request time"),
])
def test_bad_request_files(tmp_path, content, msg):
    p = tmp_path / "bad.csv"
    p.write_text(content)
    with pytest.raises(ValueError, match=msg):
        read_requests(p, 20)


def test_allocation_output_format(tmp_path, cfg):
    reqs = RequestGenerator(cfg).generate(0, 900)
    _, res = run_sim(cfg, reqs)
    out = tmp_path / "alloc.csv"
    write_allocation(out, res)
    rows = read_allocation(out)
    assert list(rows[0].keys()) == OUTPUT_HEADER
    req_rows = [r for r in rows if r["event"] == "REQUEST"]
    stop_rows = [r for r in rows if r["event"] == "STOP"]
    assert len(req_rows) == len(reqs) and len(stop_rows) == len(res.stops)
    assert requests_from_rows(rows) == reqs              # same format as the input list
    assert all(r["elevator"] in "ABCD" and r["elevator"] for r in rows)
    times = [float(r["time"]) for r in rows]
    assert times == sorted(times)
    for r in stop_rows:
        assert r["src"] == r["target"]
    for r in req_rows:
        assert float(r["journey_s"]) >= float(r["wait_s"]) >= 0


def test_metrics_json(tmp_path, cfg):
    import json
    _, res = run_sim(cfg, [Request(0, 0, 5)])
    p = tmp_path / "m.json"
    write_metrics(p, res, {"note": "x"})
    data = json.loads(p.read_text())
    assert data["delivered"] == 1 and data["note"] == "x" and data["algorithm"] == "mci"


def test_read_allocation_rejects_wrong_header(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        read_allocation(p)
