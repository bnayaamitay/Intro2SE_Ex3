"""Command line and GUI smoke tests."""

import json
import os
import sys

import pytest

from elevator_sim.cli import main
from elevator_sim.io_formats import read_output, read_requests


def test_cli_generate_simulate_score(tmp_path, capsys):
    req = tmp_path / "requests.csv"
    assert main(["generate", "--preset", "light", "--duration", "600", "--seed", "4", "-o", str(req)]) == 0
    rq = read_requests(req)
    out, met = tmp_path / "output.csv", tmp_path / "m.json"
    assert main(["simulate", "-r", str(req), "-o", str(out), "-m", str(met), "-a", "greedy"]) == 0
    rows = read_output(out)
    assert sum(r["event"] == "ASSIGN" for r in rows) == len(rq)
    assert json.loads(met.read_text())["algorithm"] == "greedy"
    capsys.readouterr()
    assert main(["score", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["completed"] == len(rq)


def test_cli_validate(tmp_path, capsys):
    assert main(["validate"]) == 0
    assert "4 elevators" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text('{"seed": 1, "building": {"name": "x", "floors": {"min": 3, "max": 1}, "elevators": []}}')
    assert main(["-b", str(bad), "validate"]) == 1
    assert "max must be >= min" in capsys.readouterr().err


@pytest.mark.native
def test_cli_simulate_through_host_build(tmp_path, native_binary, capsys):
    out, met = tmp_path / "a.csv", tmp_path / "m.json"
    assert main(["simulate", "--preset", "light", "--duration", "300", "-t", "subprocess",
                 "-o", str(out), "-m", str(met)]) == 0
    assert "remote" in json.loads(met.read_text())
    assert main(["esp", "-t", "subprocess"]) == 0
    assert "PONG" in capsys.readouterr().out


def test_cli_benchmark_writes_markdown(tmp_path):
    out = tmp_path / "bench.md"
    assert main(["benchmark", "--presets", "light", "--seeds", "1", "--duration", "300", "--out", str(out)]) == 0
    text = out.read_text()
    assert "MCI + parking (ours)" in text and "| Algorithm |" in text


# ------------------------------------------------------------------ GUI
def _has_display() -> bool:
    return sys.platform == "darwin" or bool(os.environ.get("DISPLAY"))


@pytest.mark.gui
@pytest.mark.skipif(not _has_display(), reason="no display")
def test_gui_smoke(cfg, tmp_path):
    tk = pytest.importorskip("tkinter")
    from elevator_sim.gui.app import ElevatorApp
    from elevator_sim.gui.svg_export import canvas_to_svg
    from elevator_sim.model import PassengerState
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk cannot open a window")
    try:
        root.geometry("1400x900")
        app = ElevatorApp(root, cfg)
        root.update()
        app._select_src(13)
        app._call(2)                                   # the kiosk call from the assignment
        trip = app.my_trips[-1]
        assert trip.src == 13 and trip.target == 2 and trip.car_id is not None
        app.traffic.set("lunch")
        app._apply_traffic()
        app.sim.advance_to(240)
        for _ in range(3):
            app._redraw()
            root.update()
        assert trip.state == PassengerState.DELIVERED
        values = app.tree.item(str(trip.pid))["values"]
        assert values[2] == "arrived ✔"
        assert len(app.view.find_withtag("dyn")) > 50 and len(app.view.find_withtag("static")) > 100
        svg = canvas_to_svg(app.view)
        assert svg.startswith("<svg") and svg.count("<") > 500
        app.algorithm.set("nearest")
        app.reset()
        assert app.sim.allocator.name == "nearest" and not app.my_trips
        # a building with basement floors and a car that skips floors
        app._select_src(app.cfg.floors[-1])
        assert app.kiosk.source == app.cfg.floors[-1]
    finally:
        root.destroy()


@pytest.mark.gui
@pytest.mark.skipif(not _has_display(), reason="no display")
def test_gui_odd_building_renders(tmp_path):
    tk = pytest.importorskip("tkinter")
    from elevator_sim.gui.app import ElevatorApp

    from .conftest import building, elevator, make_cfg
    cfg = make_cfg(building(floors={"min": -3, "max": 12}, elevators=[
        elevator("E1", {"min": -3, "max": 12}), elevator("X", [0, 8, 9, 10, 11, 12])]))
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk cannot open a window")
    try:
        app = ElevatorApp(root, cfg)
        root.update()
        app._select_src(-3)
        assert app._reachable(-3) == set(range(-2, 13))      # X does not stop at -3
        app._select_src(8)
        assert -3 in app._reachable(8)
        app._call(11)
        app.sim.advance_to(60)
        app._redraw()
        root.update()
    finally:
        root.destroy()


@pytest.mark.gui
@pytest.mark.skipif(not _has_display(), reason="no display")
def test_gui_link_fallback_and_csv_replay(cfg, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from pathlib import Path
    from tkinter import messagebox

    from elevator_sim.gui import app as gui_app
    errors = []
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **k: errors.append(a))
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk cannot open a window")
    try:
        root.geometry("1280x720")
        from elevator_sim.config import SimulationConfig
        challenge = Path(__file__).resolve().parents[1] / "challenge"
        app = gui_app.ElevatorApp(root, SimulationConfig.load(challenge / "four-elevators.config.json"))
        root.update()
        assert app.session.summary()[0] == "off" and "local Python" in app.pill.label.cget("text")
        # a failed connection keeps the local allocator and shows the error
        import socket
        import time
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        app.connect("127.0.0.1", port)
        end = time.time() + 6
        while time.time() < end and not app.session.error:
            root.update()
            app.ui.poll()
            time.sleep(0.02)
        assert app.session.summary()[0] == "error" and app.sim.allocator.name == "mci"
        # CSV replay
        csv = challenge / "requests.morning.csv"
        assert app.replay_requests(str(csv))
        app.sim.advance_to(120)
        assert len(app.sim.passengers) > 0
        n = len(errors)
        assert not app.replay_requests(str(csv) + ".missing") and len(errors) == n + 1
        app._redraw()
        root.update()
    finally:
        root.destroy()
