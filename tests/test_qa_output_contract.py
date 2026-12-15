"""QA checks for the four-elevator challenge outputs and metrics (independent of the developer's tests)."""

import csv
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = ROOT / "challenge"
OUTPUTS = sorted(CHALLENGE.glob("output_*.csv"))
METRICS = sorted(CHALLENGE.glob("metrics_*.json"))
HEADER = ["request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"]


def _requests():
    with open(CHALLENGE / "requests.morning.csv", newline="") as f:
        return {r["request_id"]: r for r in csv.DictReader(f)}


def _rows(path):
    with open(path, newline="") as f:
        rd = csv.reader(f)
        header = next(rd)
        return header, [dict(zip(HEADER, row)) for row in rd if row]


def _rids(stop_row):
    return [] if stop_row["request_id"] in ("-", "") else stop_row["request_id"].split(";")


@pytest.mark.parametrize("path", OUTPUTS, ids=lambda p: p.name)
def test_every_pickup_dropoff_has_matching_stop_row(path):
    _, rows = _rows(path)
    stops = [r for r in rows if r["event"] == "STOP"]
    for r in rows:
        if r["event"] not in ("PICKUP", "DROPOFF"):
            continue
        match = [s for s in stops if s["elevator_id"] == r["elevator_id"]
                 and s["floor"] == r["floor"] and s["time_s"] == r["time_s"]
                 and r["request_id"] in _rids(s)]
        assert match, f"{path.name}: {r['request_id']} {r['event']} t={r['time_s']} has no STOP row"


@pytest.mark.parametrize("path", OUTPUTS, ids=lambda p: p.name)
def test_no_stop_lists_request_before_its_assign(path):
    _, rows = _rows(path)
    assign = {r["request_id"]: float(r["time_s"]) for r in rows if r["event"] == "ASSIGN"}
    for s in (r for r in rows if r["event"] == "STOP"):
        for rid in _rids(s):
            assert rid in assign, f"{path.name}: STOP lists {rid} without ASSIGN"
            assert float(s["time_s"]) >= assign[rid] - 1e-9, (
                f"{path.name}: STOP t={s['time_s']} lists {rid} before ASSIGN t={assign[rid]}")


@pytest.mark.parametrize("path", OUTPUTS, ids=lambda p: p.name)
def test_header_and_request_columns_preserved(path):
    header, rows = _rows(path)
    assert header == HEADER
    reqs = _requests()
    for r in rows:
        if r["event"] == "STOP":
            continue
        req = reqs[r["request_id"]]
        assert (r["src"], r["dst"]) == (req["src"], req["dst"]), f"{path.name}: {r}"
        if r["event"] == "ASSIGN":
            assert float(r["time_s"]) == pytest.approx(float(req["time_s"]))


@pytest.mark.parametrize("path", OUTPUTS, ids=lambda p: p.name)
def test_each_request_has_exactly_one_assign_pickup_dropoff(path):
    _, rows = _rows(path)
    counts = {}
    for r in rows:
        if r["event"] != "STOP":
            counts.setdefault(r["request_id"], {}).setdefault(r["event"], 0)
            counts[r["request_id"]][r["event"]] += 1
    assert set(counts) == set(_requests()), f"{path.name}: request ids differ"
    for rid, c in counts.items():
        assert c == {"ASSIGN": 1, "PICKUP": 1, "DROPOFF": 1}, f"{path.name}: {rid} {c}"


@pytest.mark.parametrize("path", METRICS, ids=lambda p: p.name)
def test_metrics_have_sensor_and_twin_keys(path):
    data = json.loads(path.read_text())
    assert "twin_corrections" in data
    assert "door_obstructions" in data
    assert "sensor_alarms" in data
    assert data["delivered"] == data["requests"] == 48


def test_esp32_metrics_labelled_as_host_build():
    data = json.loads((CHALLENGE / "metrics_esp32.json").read_text())
    assert data["algorithm"] == "mci@host-firmware"
    assert data["remote"]["target"] == "host build"


def test_docs07_total_journey_matches_metrics():
    doc = (ROOT / "docs" / "07_results.md").read_text()
    for name, label in [("mci", "MCI + parking"), ("round_robin", "Round robin")]:
        total = round(json.loads((CHALLENGE / f"metrics_{name}.json").read_text())["total_journey_s"])
        assert f"{total}" in doc, f"docs/07 missing total {total} for {label}"
