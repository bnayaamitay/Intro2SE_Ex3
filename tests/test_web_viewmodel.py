"""The page's pure logic: served floors, why a car has no value, and smooth car motion (needs macOS ``jsc``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from elevator_sim.config import SimulationConfig
from elevator_sim.web.controller import SimController
from elevator_sim.web.server import STATIC

ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = ROOT / "challenge/four-elevators.config.json"
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
needs_js = pytest.mark.skipif(not JSC.exists(), reason="no JavaScript engine")


@pytest.fixture
def run_js(tmp_path):
    """Run a script that sees the view model as ``vm`` and ends with ``answer(value)``."""
    def run(body: str):
        script = tmp_path / "check.mjs"
        script.write_text(f'import * as vm from "{STATIC / "viewmodel.js"}";\n'
                          f"const answer = (value) => print(JSON.stringify(value));\n{body}", encoding="utf-8")
        out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, timeout=30, check=True)
        return json.loads(out.stdout)
    return run


@needs_js
def test_served_floors_of_the_challenge_building(run_js):
    hello = SimController(SimulationConfig.load(CHALLENGE)).hello()
    labels, passed = run_js(f"""
const hello = {json.dumps(hello)};
answer([hello.cars.map((c) => vm.fmtFloors(c.floors, hello.floors)),
        hello.cars.map((c) => vm.passedFloors(c.floors, hello.floors))]);
""")
    assert labels == ["-2 to 20", "0, 10–20", "-2 to 20", "-2 to 9"]
    assert passed == [[], [[1, 9]], [], []]


@needs_js
def test_floor_runs_follow_the_floors_of_the_building(run_js):
    assert run_js("""
answer([vm.fmtFloors([12, 14], [11, 12, 14, 15]), vm.fmtFloors([0, 2, 4], [0, 1, 2, 3, 4]), vm.fmtFloors([3]),
        vm.passedFloors([0, 2, 5], [0, 1, 2, 3, 4, 5, 6])]);
""") == ["12–14", "0, 2, 4", "3", [[1, 1], [3, 4]]]


@needs_js
@pytest.mark.parametrize(("mode", "src", "dst", "scores", "value", "detail"), [
    ("mci", 0, 14, [5, None], "not eligible", "Does not serve floor 14"),
    ("mci", 14, 12, [5, None], "not eligible", "Does not serve floors 14 or 12"),
    ("round_robin", 0, 14, [5, None], "not eligible", "Does not serve floor 14"),
    ("round_robin", 0, 5, [5, None], "not its turn", "Serves both floors, another car is next"),
    ("mci", 0, 5, [5, None], "skipped", "Silent: this car stopped reporting"),
    ("mci", 0, 5, [None, None], "not compared", "Too many people to compare the cars"),
])
def test_a_car_without_a_value_says_why(run_js, mode, src, dst, scores, value, detail):
    cars = [{"id": f"E{i + 1}", "score": s, "wait": 1, "journey": 2} for i, s in enumerate(scores)]
    decision = {"mode": mode, "winner": "E1", "src": src, "dst": dst, "cars": cars}
    card = run_js(f"""
const specs = [{{ id: "E1", floors: [0, 5, 12, 14] }}, {{ id: "E2", floors: [0, 5] }}];
answer(vm.describeDecision({json.dumps(decision)}, specs).cards[1]);
""")
    assert (card["value"], card["detail"]) == (value, detail)
    assert not card["eligible"] and card["brief"]


@needs_js
def test_the_plan_line_names_the_parking_floor(run_js):
    assert run_js("""
answer([{ queue: [3, 7], park: null }, { queue: [], park: 0 }, { queue: [], park: null }].map(vm.carPlan));
""") == ["Next: 3 · 7", "Parking at floor 0", "Idle"]


@needs_js
def test_a_car_sent_elsewhere_turns_without_a_jump(run_js):
    path = run_js("""
const motion = new vm.CarMotion(), path = [];
const at = (y, door = 0) => motion.step([{ y, door }], 1 / 60)[0];
at(0);
for (let i = 1; i <= 60; i++) path.push(at(i / 6).y);       // 10 floors per second upwards ...
for (let i = 1; i <= 90; i++) path.push(at(Math.max(4, 10 - i / 6)).y);   // ... then sent back down to 4
answer(path);
""")
    steps = [b - a for a, b in zip(path, path[1:])]
    changes = [abs(b - a) for a, b in zip(steps, steps[1:])]
    assert max(map(abs, steps)) < 0.2 and max(changes) < 0.1
    assert path[-1] == pytest.approx(4, abs=0.01) and min(path[60:]) >= 4 - 1e-9      # it never swings past


@needs_js
def test_a_leap_in_time_becomes_a_short_ride_with_closed_doors(run_js):
    ride = run_js("""
const motion = new vm.CarMotion();
motion.step([{ y: 0, door: 0 }], 1 / 60);
motion.leap();
const ride = [];
for (let i = 0; i < 120; i++) { const c = motion.step([{ y: 15, door: 1 }], 1 / 60)[0]; ride.push([c.y, c.door]); }
answer(ride);
""")
    heights = [y for y, _ in ride]
    assert heights == sorted(heights) and max(b - a for a, b in zip(heights, heights[1:])) < 1
    assert ride[-1] == [pytest.approx(15, abs=0.01), pytest.approx(1, abs=0.01)]
    assert all(door < 0.01 for y, door in ride if y < 14.5)


@needs_js
def test_only_restarts_and_skips_count_as_leaps(run_js):
    assert run_js("""
const at = (t, speed = 10) => ({ t, speed });
answer([vm.isLeap(undefined, at(5), 0.05), vm.isLeap(at(5), at(5.5), 0.05), vm.isLeap(at(5), at(0), 0.05),
        vm.isLeap(at(5), at(30), 0.05), vm.isLeap(at(5, 40), at(7, 40), 0.05)]);
""") == [False, False, True, True, False]


def test_the_snapshot_names_the_parking_floor_only_while_a_free_car_drives_there():
    sim = SimController(SimulationConfig.load(CHALLENGE))
    sim.run(sim.preview_sample("morning")["id"])
    seen = set()
    for _ in range(3000):
        sim.tick(0.05)
        for state, car in zip(sim.snapshot()["cars"], sim.sim.elevators):
            if state["park"] is not None:
                seen.add(car.name)
                assert not state["queue"] and state["park"] in car.served
    assert seen
