"""GUI behaviour with the board link: layout, non-blocking Tk thread, reconnect, CSV replay (needs a display)."""

import os
import socket
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import pytest

from elevator_sim.board.session import LinkState
from elevator_sim.config import SimulationConfig
from elevator_sim.gui import app as gui_app
from elevator_sim.gui import connect_presenter
from elevator_sim.gui.widgets import ScrollFrame

from .board_fakes import FakeBoardServer, OldBoard

CHALLENGE = Path(__file__).resolve().parents[1] / "challenge"
pytestmark = [pytest.mark.gui, pytest.mark.skipif(not (sys.platform == "darwin" or os.environ.get("DISPLAY")),
                                                  reason="no display")]


def base_cfg():
    return SimulationConfig.load(CHALLENGE / "four-elevators.config.json")


def chooser_for(cfg):
    def choose(req):
        return next(e.id for e in cfg.elevators if e.serves(req["src"]) and e.serves(req["dst"]))
    return choose


@pytest.fixture
def window(monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(connect_presenter.ConnectPresenter, "usb_ready", lambda self: False)
    made, apps = [], []

    def make(cfg=None, geometry=None, transport=None):
        try:
            root = tk.Tk()
        except tk.TclError:
            pytest.skip("Tk cannot open a window")
        made.append(root)
        app = gui_app.ElevatorApp(root, cfg or base_cfg(), None, transport, store=tmp_path / "board.json")
        if geometry:
            root.geometry(geometry)
        for _ in range(3):
            root.update()
        apps.append(app)
        return root, app

    make.shown = shown
    yield make
    for app in apps:                                       # stop worker threads that still reference Tk objects
        app.session.disconnect()
    time.sleep(0.2)
    for r in made:
        try:
            r.destroy()
        except tk.TclError:
            pass


def pump(root, app, cond, limit=6.0):
    end = time.time() + limit
    while time.time() < end:
        root.update()
        app.ui.poll()
        if cond():
            return True
        time.sleep(0.02)
    return False


def inside(w, root):
    return (w.winfo_rootx() + w.winfo_width() <= root.winfo_rootx() + root.winfo_width() + 1
            and w.winfo_rooty() + w.winfo_height() <= root.winfo_rooty() + root.winfo_height() + 1)


@pytest.mark.parametrize("geom", ["1280x800", "1440x900", "1100x660"])
def test_toolbar_and_link_bar_are_never_clipped(window, geom):
    """B1: every control is fully visible; the toolbar wraps instead of cutting things off."""
    root, app = window(geometry=geom)
    app.session.state = LinkState.LOST
    app.session.error = "cannot reach 192.168.4.1:5005 (timed out) " + "very long reason " * 9    # ~190 chars
    app._draw_link()
    assert len(app.pill.full_text) > 150 and len(app.pill.label.cget("text")) <= gui_app.STATUS_MAX_CHARS
    assert app.pill.label.cget("text").endswith("…")
    root.update()
    top, link_bar = root.winfo_children()[0], root.winfo_children()[1]
    for bar in (top, link_bar):
        for w in bar.winfo_children():
            assert w.winfo_ismapped() and w.winfo_height() > 1, f"{w} not shown at {geom}"
            assert inside(w, root), f"{w} cut at {geom}"
            assert w.winfo_width() >= w.winfo_reqwidth() - 2, f"{w} squeezed at {geom}"
    assert app.lbl_clock.winfo_ismapped() and app.btn_run.winfo_ismapped()


@pytest.mark.parametrize("geom", ["1280x800", "1440x900", "1100x660"])
def test_right_panel_and_status_table_fit(window, geom):
    root, app = window(geometry=geom)
    app.replay_requests(str(CHALLENGE / "requests.morning.csv"))
    app.sim.advance_to(600)
    app._redraw()
    root.update()
    assert inside(app.side, root) and inside(app.status, root)
    assert app.side.inner.winfo_reqwidth() <= app.side.canvas.winfo_width()


def test_connect_twice_keeps_status_and_allocator_in_step(window):
    """B2: a second Connect on a one-client board."""
    board = FakeBoardServer()
    root, app = window()
    app.connect("127.0.0.1", board.port)
    assert pump(root, app, lambda: app.session.connected)
    assert app.sim.allocator.name == "mci@esp32" and app.allocator_name.get() == gui_app.ESP32_WIFI
    app.connect("127.0.0.1", board.port)
    app.connect("localhost", board.port)                  # different spelling: reconnect, not a desync
    assert pump(root, app, lambda: app.session.connected and app.session.host == "localhost")
    assert pump(root, app, lambda: "Connected" in app.pill.label.cget("text"))      # redrawn by the tick
    assert app.sim.allocator.name == "mci@esp32"
    assert board.max_active == 1 and board.busy_replies == 0
    assert str(app.btn_disconnect.state()).find("disabled") < 0
    app.disconnect()
    assert pump(root, app, lambda: app.allocator_name.get() == gui_app.LOCAL)
    board.close()


def test_remote_start_connects_in_background_and_unreachable_falls_back(window):
    from dataclasses import replace
    board = FakeBoardServer()
    cfg = base_cfg()
    cfg = cfg.with_overrides(remote=replace(cfg.remote, host="127.0.0.1", port=board.port, timeout_s=1.0))
    root, app = window(cfg=cfg, transport="tcp")
    assert pump(root, app, lambda: app.session.connected)
    assert app.allocator_name.get() == gui_app.ESP32_WIFI
    board.close()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cfg = cfg.with_overrides(remote=replace(cfg.remote, port=port))
    root2, app2 = window(cfg=cfg, transport="tcp")
    assert pump(root2, app2, lambda: app2.session.state is LinkState.DISCONNECTED and app2.session.error)
    assert pump(root2, app2, lambda: "local Python" in app2.pill.label.cget("text"))      # redrawn by the tick
    assert app2.allocator_name.get() == gui_app.LOCAL


def test_tk_thread_never_waits_for_a_slow_board_and_time_stands_still(window):
    """B4: 300 ms per answer; no Tk-side call may take long, requests are answered in order."""
    board = FakeBoardServer(delay_s=0.3)
    cfg = base_cfg()
    board.chooser = chooser_for(cfg)
    root, app = window(cfg=cfg)
    t0 = time.perf_counter()
    app.connect("127.0.0.1", board.port)
    assert pump(root, app, lambda: app.session.connected)
    slowest = 0.0

    def timed(fn, *a):
        nonlocal slowest
        t = time.perf_counter()
        fn(*a)
        slowest = max(slowest, time.perf_counter() - t)
    timed(app.reset)                                       # the old code did network I/O here
    app.replay_requests(str(CHALLENGE / "requests.morning.csv"))
    app.running = False                                    # this test drives the simulation by hand
    first = app.sim.next_request()
    assert first is not None
    for _ in range(40):
        timed(app._advance, app.sim.now + 5000)
        root.update()
        app.ui.poll()
        if app.waiting:
            break
    assert app.waiting and app.sim.now <= first.time_s + 1e-9, "sim time must not pass a pending request"
    assert pump(root, app, lambda: app._remote().request_state(first.request_id) == "ready")
    timed(app._advance, app.sim.now + 5000)
    assert first.request_id in app.sim.by_request_id        # applied after the answer arrived
    assert slowest < 0.1, f"Tk thread blocked for {slowest:.3f}s"
    assert time.perf_counter() - t0 > 0.3
    app.disconnect()
    board.close()


def test_kiosk_call_through_the_board_is_not_blocking(window):
    board = FakeBoardServer(delay_s=0.2)
    cfg = base_cfg()
    board.chooser = chooser_for(cfg)
    root, app = window(cfg=cfg)
    app.connect("127.0.0.1", board.port)
    assert pump(root, app, lambda: app.session.connected)
    t = time.perf_counter()
    app._select_src(0)
    app._call(3)
    assert time.perf_counter() - t < 0.1
    for _ in range(60):
        app._tick()
        if app.my_trips:
            break
        pump(root, app, lambda: False, 0.05)
    assert app.my_trips and app.my_trips[-1].target == 3
    app.disconnect()
    board.close()


def test_wheel_stays_bound_while_the_pointer_moves_between_children(window):
    """B5: <Leave> fires when entering a child widget; the scroll binding must survive that."""
    root, app = window()
    frame = ScrollFrame(root, width=200)
    frame.pack()
    child = tk.Label(frame.inner, text="x")
    child.pack()
    root.update()
    frame._grab_wheel(None)
    assert root.bind_all("<MouseWheel>")
    x, y = child.winfo_rootx() + 2, child.winfo_rooty() + 2

    class Leave:
        x_root, y_root = x, y
    frame._release_wheel(Leave)
    assert root.bind_all("<MouseWheel>"), "released although the pointer is still inside the frame"
    Leave.x_root, Leave.y_root = -50, -50
    frame._release_wheel(Leave)
    assert not root.bind_all("<MouseWheel>")


def test_replay_challenge_csv_delivers_every_request(window):
    from elevator_sim.gui.connection import load_replay
    from elevator_sim.model import PassengerState
    root, app = window()
    n = len(load_replay(str(CHALLENGE / "requests.morning.csv"), app.cfg.floors))
    assert app.replay_requests(str(CHALLENGE / "requests.morning.csv"))
    app.sim.advance_to(app.sim.last_request_time + 900)
    done = sum(1 for p in app.sim.passengers.values() if p.state == PassengerState.DELIVERED)
    assert len(app.sim.passengers) == n and done == n


def test_connect_dialog_builds_and_mirrors_the_link(window):
    root, app = window()
    app.open_connect_dialog()
    root.update()
    dlg = app.dialog
    assert "Not connected" in dlg.pill.label.cget("text")
    board = FakeBoardServer()
    app.connect("127.0.0.1", board.port)
    assert pump(root, app, lambda: app.session.connected)
    assert "Connected" in dlg.pill.label.cget("text") and str(dlg.btn_disc.state()).find("disabled") < 0
    dlg.presenter.find()                                   # B3: while connected the board is listed, not "no board"
    assert pump(root, app, lambda: dlg._boards)
    assert dlg._boards[0].connected and "No board" not in dlg.msg.cget("text")
    assert board.busy_replies == 0
    dlg.destroy()
    app.disconnect()
    board.close()


def test_connect_dialog_disables_connect_and_disconnect_while_busy(window):
    root, app = window()
    app.open_connect_dialog()
    root.update()
    dlg = app.dialog
    assert "disabled" in str(dlg.btn_cancel.state())
    dlg.set_busy(True)
    assert "disabled" in str(dlg.btn_connect.state()) and "disabled" in str(dlg.btn_disc.state())
    assert "disabled" not in str(dlg.btn_cancel.state())
    dlg.refresh()                                            # a link update must not re-enable them
    assert "disabled" in str(dlg.btn_connect.state()) and "disabled" in str(dlg.btn_disc.state())
    dlg.set_busy(False)
    assert "disabled" not in str(dlg.btn_connect.state()) and "disabled" in str(dlg.btn_cancel.state())
    dlg.destroy()


def test_network_picker_open_enterprise_secured_and_manual(window):
    from elevator_sim.board.protocol import ScanNetwork
    from elevator_sim.gui.network_picker import NetworkPicker
    root, _app = window()
    joined = []
    picker = NetworkPicker(root, lambda: None, lambda ssid, pw: joined.append((ssid, pw)), "Connect")
    picker.pack()
    picker.set_networks([ScanNetwork("Home", -50, 6, "wpa2"), ScanNetwork("Cafe", -60, 1, "open"),
                         ScanNetwork("Campus", -70, 11, "enterprise")])
    root.update()
    assert picker.btn_connect.instate(["disabled"])                  # nothing picked yet
    picker.listbox.selection_set(0)
    picker._update()
    assert picker.btn_connect.instate(["!disabled"]) and picker.ent_pass.instate(["!disabled"])
    picker.password.set("secret123")
    picker.ent_pass.focus_force()
    picker.chk_show.invoke()
    assert str(picker.ent_pass.cget("show")) == ""                    # show/hide toggle
    picker._connect()
    picker.listbox.selection_clear(0, tk.END)
    picker.listbox.selection_set(1)
    picker._update()
    assert picker.ent_pass.instate(["disabled"]) and picker.btn_connect.instate(["!disabled"])   # open: no password
    picker._connect()
    picker.listbox.selection_clear(0, tk.END)
    picker.listbox.selection_set(2)
    picker._update()
    assert picker.btn_connect.instate(["disabled"]) and "username" in picker.note.cget("text")   # enterprise
    picker.other.set(True)
    picker._toggle_other()
    picker.ssid.set("Hidden Net")
    picker.password.set("hiddenpass1")
    picker._connect()
    assert joined == [("Home", "secret123"), ("Cafe", ""), ("Hidden Net", "hiddenpass1")]
    picker.set_busy(True)
    assert picker.btn_connect.instate(["disabled"]) and picker.btn_scan.instate(["disabled"])


@pytest.mark.parametrize("hello", [OldBoard.hello, "PONG SmartElevatorESP32"], ids=["2.0.0", "no version"])
def test_old_firmware_must_be_flashed_again_and_python_decides(window, hello):
    from dataclasses import replace
    board = OldBoard()
    board.hello = hello
    cfg = base_cfg()
    cfg = cfg.with_overrides(remote=replace(cfg.remote, host="127.0.0.1", port=board.port, timeout_s=1.0))
    root, app = window(cfg=cfg, transport="tcp")
    app.running = True
    assert pump(root, app, lambda: window.shown)
    title, text = window.shown[0][:2]
    assert "flash the board again" in text and "ERR" not in text and "connection lost" not in title
    assert app.allocator_name.get() == gui_app.LOCAL
    app.running = True
    assert pump(root, app, lambda: app.sim.now > 0)
    assert len(window.shown) == 1
    board.close()
