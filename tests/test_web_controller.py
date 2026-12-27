"""The web controller: same results as the command line, CSV checks and playback controls."""

from __future__ import annotations

from pathlib import Path

import pytest

from elevator_sim import cli
from elevator_sim.config import SimulationConfig
from elevator_sim.web.controller import SimController
from elevator_sim.web.csvload import CsvError, parse_csv

ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = ROOT / "challenge"


def run_to_end(sim: SimController, speed: float = 40.0) -> None:
    sim.command("speed", speed)
    sim.command("start")
    for _ in range(20000):
        sim.tick(0.25)
        if not sim.running:
            return
    raise AssertionError("the run did not finish")


@pytest.mark.parametrize("explain", [True, False])
def test_web_output_is_byte_identical_to_the_cli(tmp_path, explain):
    building, requests = CHALLENGE / "four-elevators.config.json", CHALLENGE / "requests.morning.csv"
    out = tmp_path / "cli.csv"
    assert cli.main(["-b", str(building), "simulate", "-r", str(requests), "-o", str(out),
                     "-m", str(tmp_path / "m.json")]) == 0
    sim = SimController(SimulationConfig.load(building), explain=explain)
    preview = sim.preview(requests.name, requests.read_text(encoding="utf-8"))
    sim.run(preview["id"])
    run_to_end(sim, speed=7.0)
    assert sim.output_csv() == out.read_bytes()


def test_decisions_report_every_car_and_the_cheapest_wins():
    sim = SimController(SimulationConfig.load())
    sim.drain_events()
    sim.command("call", {"src": 0, "dst": 7})
    decision = next(data for name, data in sim.drain_events() if name == "decision")
    scores = [c["score"] for c in decision["cars"]]
    assert len(scores) == 4 and decision["source"] == "python"
    assert decision["winner"] == decision["cars"][scores.index(min(scores))]["id"]
    assert all(c["wait"] >= 0 and c["journey"] > c["wait"] for c in decision["cars"])


def test_step_stops_after_one_decision():
    sim = SimController(SimulationConfig.load())
    sim.run(sim.preview_sample("morning")["id"])
    sim.command("pause")
    sim.drain_events()
    for _ in range(2):
        sim.command("step")
        sim.tick(0.01)
        assert not sim.running
        assert [name for name, _ in sim.drain_events()].count("decision") == 1


def test_pause_on_decision_and_reset_replays_the_file():
    sim = SimController(SimulationConfig.load())
    sim.command("pause_on_decision", True)
    sim.run(sim.preview_sample("lunch")["id"])
    sim.command("speed", 40)
    for _ in range(100):
        sim.tick(0.25)
    assert not sim.running and len(sim.snapshot()["people"]) == 1
    sim.command("reset")
    state = sim.snapshot()
    assert state["t"] == 0 and state["file"]["name"] == "lunch.csv" and not state["people"]
    sim.command("clear")
    assert sim.snapshot()["file"] is None


@pytest.mark.parametrize("sample", ["morning", "lunch", "evening", "example"])
def test_every_sample_is_valid(sample):
    assert SimController(SimulationConfig.load()).preview_sample(sample)["count"] > 0


HEADER = "request_id,time_s,src,dst\n"


@pytest.mark.parametrize(("text", "line", "words"), [
    ("id,time\n", 1, "header"),
    (HEADER, None, "no requests"),
    (HEADER + "R1,1,0,5\nR1,2,0,5\n", 3, "duplicate"),
    (HEADER + "R1,5,0,5\nR2,2,0,5\n", 3, "sorted"),
    (HEADER + "R1,1,0,99\n", 2, "floor outside"),
    (HEADER + "R1,x,0,5\n", 2, "time_s must be a number"),
    (HEADER + "R1,1\n", 2, ""),
    (HEADER + "R1,1,0,5\ufffd\n", None, "UTF-8"),
])
def test_csv_errors_name_the_line_and_the_fix(text, line, words):
    with pytest.raises(CsvError) as info:
        parse_csv(text, SimulationConfig.load().building)
    assert info.value.line == line and words in str(info.value) and info.value.hint


def test_csv_accepts_bom_and_crlf():
    text = "\ufeff" + HEADER.replace("\n", "\r\n") + "R1,1,0,5\r\n"
    assert len(parse_csv(text, SimulationConfig.load().building)) == 1


@pytest.mark.parametrize(("op", "value"), [("nope", None), ("speed", "fast"), ("algorithm", "x"),
                                           ("allocator", "esp32"), ("call", {"src": 1, "dst": 1})])
def test_bad_commands_are_rejected(op, value):
    with pytest.raises(ValueError):
        SimController(SimulationConfig.load()).command(op, value)
