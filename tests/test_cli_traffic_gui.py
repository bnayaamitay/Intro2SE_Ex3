import json
import os
import sys

import pytest

from elevator_sim.cli import main
from elevator_sim.dispatch import create_dispatcher
from elevator_sim.dispatch.traffic import TrafficAnalyzer
from elevator_sim.io_formats import read_allocation, read_requests
from elevator_sim.simulator import Simulation


# ------------------------------------------------------------------ CLI
def test_cli_generate_and_simulate(tmp_path, capsys):
    req = tmp_path / "req.csv"
    assert main(["generate", "--preset", "light", "--duration", "600", "--seed", "4", "-o", str(req)]) == 0
    reqs = read_requests(req)
    out, met = tmp_path / "alloc.csv", tmp_path / "m.json"
    assert main(["simulate", "-r", str(req), "-o", str(out), "-m", str(met), "-a", "greedy"]) == 0
    rows = read_allocation(out)
    assert sum(r["event"] == "REQUEST" for r in rows) == len(reqs)
    assert json.loads(met.read_text())["algorithm"] == "greedy"
    assert "delivered" in capsys.readouterr().out


@pytest.mark.native
def test_cli_simulate_through_host_build(tmp_path, native_binary):
    out, met = tmp_path / "a.csv", tmp_path / "m.json"
    assert main(["simulate", "--preset", "light", "--duration", "300", "-t", "subprocess",
                 "-o", str(out), "-m", str(met)]) == 0
    assert "remote" in json.loads(met.read_text())


def test_cli_reports_errors(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"building": {"num_floors": 1}}')
    assert main(["--config", str(bad), "generate", "-o", str(tmp_path / "x.csv")]) == 1
    assert "num_floors" in capsys.readouterr().err


def test_cli_benchmark_writes_markdown(tmp_path):
    out = tmp_path / "bench.md"
    assert main(["benchmark", "--presets", "light", "--seeds", "1", "--duration", "300", "--out", str(out)]) == 0
    text = out.read_text()
    assert "MCI + parking (ours)" in text and "| Algorithm |" in text


# -------------------------------------------------------------- traffic
def test_traffic_pattern_detection():
    t = TrafficAnalyzer(20, 0, window_s=300)
    for i in range(30):
        t.record(i * 5.0, 0, 5 + i % 10)
    assert t.snapshot(150).pattern == "up-peak"
    t2 = TrafficAnalyzer(20, 0, window_s=300)
    for i in range(30):
        t2.record(i * 5.0, 5 + i % 10, 0)
    assert t2.snapshot(150).pattern == "down-peak"
    assert TrafficAnalyzer(20, 0).snapshot(10).pattern == "idle"


def test_traffic_window_expires_old_calls():
    t = TrafficAnalyzer(20, 0, window_s=60)
    t.record(0, 7, 3)
    assert t.demand(10)[7] > 1
    assert t.demand(100)[7] < 1


def test_parking_spreads_idle_cars(cfg):
    d = create_dispatcher(cfg)
    sim = Simulation(cfg, d)
    # all four cars wait at the lobby: an idle car should spread out upwards
    spread = d.parking_floor(0, sim.view(), {})
    assert spread is not None and spread > 0
    # if every other car is parked high up, the lobby (demand prior) is covered by this car
    floor = d.parking_floor(0, sim.view(), {1: 19, 2: 19, 3: 19})
    assert floor is None                                # car 0 is already at the lobby


def test_parking_follows_demand(cfg):
    d = create_dispatcher(cfg)
    for i in range(40):
        d.traffic.record(i, 15, 0)
    sim = Simulation(cfg, d)
    sim.now = 40
    floor = d.parking_floor(3, sim.view(), {0: 0, 1: 0, 2: 0})
    assert floor is not None and abs(floor - 15) <= 1


# ------------------------------------------------------------------ GUI
def _has_display() -> bool:
    if sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY"))


@pytest.mark.gui
@pytest.mark.skipif(not _has_display(), reason="no display")
def test_gui_smoke(cfg):
    tk = pytest.importorskip("tkinter")
    from elevator_sim.gui.app import ElevatorApp
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk cannot open a display")
    root.withdraw()
    app = ElevatorApp(root, cfg)
    app._select_src(13)
    app._call(2)                        # kiosk call 13 -> 2
    assert len(app.my_trips) == 1
    app.sim.advance_to(app.sim.now + 300)
    app._redraw()
    trip = app.my_trips[0]
    assert trip.journey_time is not None and trip.src == 13 and trip.target == 2
    values = app.tree.item(str(trip.pid))["values"]
    assert "arrived" in str(values[2])
    app.traffic.set("lunch")
    app._apply_traffic()
    app.sim.advance_to(app.sim.now + 120)
    app._redraw()
    app._on_close()
