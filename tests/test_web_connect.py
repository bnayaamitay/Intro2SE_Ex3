"""The connection wizard of the web page against a fake board and a fake computer Wi-Fi (no real network)."""

from __future__ import annotations

import json
import time

import pytest

from elevator_sim.board.discovery import AP_HOST, AP_PASSWORD, AP_SSID
from elevator_sim.cli import build_parser
from elevator_sim.config import SimulationConfig
from elevator_sim.web import connect as web_connect
from elevator_sim.web.server import make_engine

from .board_fakes import GOOD_PASSWORD, STATION_IP, FakeNet, TwinBoard


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(web_connect, "RETRY_S", 0.05)


class Page:
    """Drives the engine the way the HTTP handlers do."""

    def __init__(self, tmp_path, transport=None, cfg=None):
        self.cfg = cfg or SimulationConfig.load()
        self.board = TwinBoard(self.cfg.settings)
        self.net = FakeNet(self.board)
        self.engine = make_engine(self.cfg, transport=transport, access=self.net.access(tmp_path / "board.json"))
        self.engine.wizard.provisioner._sleep = lambda s: time.sleep(0.02)
        self.engine.start()
        self.listener = self.engine.subscribe()
        self.seen: list = []

    def do(self, fn):
        return self.engine.submit(fn).result(5)

    def board_op(self, op, **body):
        self.do(lambda: self.engine.wizard.command(op, body))

    def sim(self, op, value=None):
        self.do(lambda: self.engine.controller.command(op, value))

    def link(self) -> dict:
        return self.do(self.engine.wizard.state)

    def snap(self) -> dict:
        return self.do(self.engine.controller.snapshot)

    def wait(self, check, seconds=8.0):
        end = time.time() + seconds
        while time.time() < end:
            self.seen += self.listener.get(0.02)
            if check():
                return
        raise AssertionError(f"timed out: {self.link()} {self.snap()['message']}")

    def connected(self, host):
        return lambda: self.link()["state"] == "connected" and self.link()["host"] == host

    def close(self):
        self.engine.stop()
        self.engine.controller.session.disconnect()
        self.board.close()


@pytest.fixture
def page(tmp_path):
    p = Page(tmp_path)
    yield p
    p.close()


def direct(page):
    page.board_op("join_hotspot", confirm=True)
    page.wait(page.connected(AP_HOST))


@pytest.mark.parametrize("op", ["join_hotspot", "move_computer"])
def test_the_computer_wifi_never_switches_without_confirm(page, op):
    for body in ({}, {"confirm": "yes"}, {"confirm": False}):
        with pytest.raises(ValueError, match="confirmation"):
            page.board_op(op, **body)
    assert page.net.switches == []


def test_direct_way_connects_and_shows_way_address_and_round_trip(page):
    direct(page)
    assert page.net.switches == [(AP_SSID, AP_PASSWORD)]
    link = page.snap()["link"]
    assert link["level"] == "ok" and link["text"].startswith(f"Direct · {AP_HOST} · ") and "ms" in link["text"]
    assert page.link()["previous"] == "Office"
    assert page.snap()["allocator"] == "python" and "esp32" in page.snap()["allocators"]


def test_shared_way_from_scan_to_the_board_on_the_new_network(page):
    direct(page)
    page.board_op("way", way="shared")
    page.board_op("scan")
    page.wait(lambda: page.link()["networks"])
    networks = {n["ssid"]: n for n in page.link()["networks"]}
    assert networks["HomeNet"]["joinable"] and not networks["Campus-Secure"]["joinable"]
    page.board_op("join", ssid="HomeNet", password=GOOD_PASSWORD)
    page.wait(lambda: page.link()["joined"] and not page.link()["busy"])
    assert page.link()["joined"] == {"ssid": "HomeNet", "ip": STATION_IP}
    assert page.net.ssid == AP_SSID                      # the computer has not moved yet
    page.board_op("move_computer", confirm=True)
    page.wait(page.connected(STATION_IP))
    assert page.net.switches[-1] == ("HomeNet", GOOD_PASSWORD)
    page.wait(lambda: page.snap()["link"]["text"].startswith(f"Network HomeNet · {STATION_IP} · "))
    assert page.engine.wizard._password == ""
    assert GOOD_PASSWORD not in json.dumps([page.link(), page.snap(), page.seen])
    assert json.loads((page.engine.wizard.store).read_text()) == {"host": STATION_IP}
    page.board_op("leave")
    page.wait(lambda: page.link()["state"] == "disconnected" and page.board.joined == "")


def test_refresh_after_a_drop_on_the_shared_network_reaches_the_board(page):
    direct(page)
    page.board_op("join", ssid="HomeNet", password=GOOD_PASSWORD)
    page.wait(lambda: page.link()["joined"] and not page.link()["busy"])
    page.board_op("move_computer", confirm=True)
    page.wait(page.connected(STATION_IP))
    page.board.drop()
    page.wait(lambda: page.link()["state"] == "lost")
    page.board_op("scan")                                # the hotspot is out of reach from HomeNet
    page.wait(lambda: page.link()["networks"])


def test_picking_another_network_starts_the_shared_way_over(page):
    direct(page)
    page.board_op("join", ssid="HomeNet", password=GOOD_PASSWORD)
    page.wait(lambda: page.link()["joined"] and not page.link()["busy"])
    page.board_op("scan")
    assert page.link()["joined"] is None and page.engine.wizard._password == ""


def test_wrong_password_stays_on_the_hotspot_and_can_retry(page):
    direct(page)
    page.board_op("join", ssid="HomeNet", password="wrong-password")
    page.wait(lambda: page.link()["level"] == "error")
    assert "wrong password" in page.link()["status"].lower() and page.link()["joined"] is None
    page.board_op("join", ssid="HomeNet", password=GOOD_PASSWORD)
    page.wait(lambda: page.link()["joined"])


def test_bad_password_and_enterprise_network_are_refused_before_sending(page):
    direct(page)
    page.board_op("scan")
    page.wait(lambda: page.link()["networks"])
    for ssid, password in (("HomeNet", "short"), ("Campus-Secure", GOOD_PASSWORD)):
        page.board_op("join", ssid=ssid, password=password)
        assert page.link()["level"] == "error"
    assert not any(line.startswith("WIFI SET") for line in page.board.lines)


def test_failed_switch_asks_for_the_wifi_menu_and_then_connects(page):
    page.net.refuse = web_connect.SWITCH_TRIES
    page.board_op("join_hotspot", confirm=True)
    page.wait(lambda: page.link()["manual"] == AP_SSID)
    page.board_op("open_settings")
    assert page.net.opened_settings == 1 and page.link()["state"] != "connected"
    page.net.ssid = AP_SSID                              # the user picked it by hand
    page.wait(page.connected(AP_HOST))
    assert page.link()["manual"] == ""


def test_find_offers_the_board_that_answers(page):
    page.net.ssid = AP_SSID
    page.board_op("find")
    page.wait(lambda: page.link()["boards"])
    assert page.link()["boards"][0]["host"] == AP_HOST


def test_find_without_a_board_is_not_an_error_and_points_to_its_wifi(page):
    page.board_op("find")
    page.wait(lambda: page.link()["status"].startswith("No board") and not page.link()["busy"])
    assert page.link()["level"] == "off" and f"join the board's Wi-Fi {AP_SSID}" in page.link()["status"]


def test_the_page_knows_whether_a_scan_runs_or_failed(page, monkeypatch):
    direct(page)
    assert page.link()["scan"] == ""
    answer = page.board._wifi
    monkeypatch.setattr(page.board, "_wifi", lambda text: "ERR scan-failed" if text == "WIFI SCAN" else answer(text))
    page.board_op("scan")
    page.wait(lambda: page.link()["scan"] == "failed")
    assert page.link()["state"] == "connected" and not page.link()["scanned"]
    monkeypatch.setattr(page.board, "_wifi", answer)
    running = page.do(lambda: (page.engine.wizard.command("scan", {}), page.engine.wizard.state())[1])
    assert running["scan"] == "running"
    page.wait(lambda: page.link()["networks"])
    assert page.link()["scan"] == ""


def test_unreachable_address_gives_up_and_can_be_cancelled(page):
    page.board_op("connect", host=AP_HOST)
    assert page.link()["busy"]
    page.board_op("cancel")
    assert not page.link()["busy"] and page.link()["state"] == "disconnected"
    with pytest.raises(ValueError):
        page.board_op("connect", host="two words")


def cli_output(page, sample="morning") -> bytes:
    """The same requests run by the Python simulator alone."""
    from elevator_sim.web.controller import SimController
    sim = SimController(page.cfg)
    sim.run(sim.preview_sample(sample)["id"])
    sim.command("speed", 40)
    while sim.running:
        sim.tick(0.25)
    return sim.output_csv()


def start_on_board(page):
    direct(page)
    page.sim("allocator", "esp32")
    page.do(lambda: page.engine.controller.run(page.engine.controller.preview_sample("morning")["id"]))
    page.sim("speed", 40)


def output_when_done(page) -> bytes:
    page.wait(lambda: not page.snap()["running"], seconds=60)
    return page.do(page.engine.controller.output_csv)


def decisions(page):
    return [data for name, data in page.seen if name == "decision"]


def test_the_fake_board_decides_the_whole_run_and_reports_its_values(page):
    start_on_board(page)
    output = output_when_done(page)
    assert output == cli_output(page)
    assert page.board.decided and {d["source"] for d in decisions(page)} == {"esp32"}
    assert all(c["score"] is not None for c in decisions(page)[0]["cars"])


@pytest.mark.parametrize("recover", ["python", "reconnect"])
def test_lost_link_pauses_then_continues_with_the_same_result(page, recover):
    start_on_board(page)
    page.wait(lambda: len(page.board.decided) >= 5, seconds=30)
    page.board.drop()
    page.wait(lambda: page.snap()["down"])
    state = page.snap()
    assert not state["running"] and state["link"]["level"] == "error" and state["t"] > 0
    with pytest.raises(ValueError, match="link is down"):
        page.sim("start")
    before = len(page.board.decided)
    if recover == "python":
        page.sim("allocator", "python")
    else:
        page.board_op("connect", host=AP_HOST)
        page.wait(page.connected(AP_HOST))
    page.wait(lambda: not page.snap()["down"])
    assert page.snap()["link"]["level"] == "ok"
    assert page.snap()["t"] == pytest.approx(state["t"])          # the run carries on, it does not restart
    page.sim("start")
    assert output_when_done(page) == cli_output(page)
    assert (len(page.board.decided) == before) is (recover == "python")


def test_started_for_the_board_it_decides_as_soon_as_it_answers(tmp_path):
    cfg = SimulationConfig.load()
    board = TwinBoard(cfg.settings)
    net = FakeNet(board, AP_SSID)
    engine = make_engine(cfg, transport="tcp", access=net.access(tmp_path / "b.json"))
    engine.start()
    end = time.time() + 6
    while time.time() < end and engine.submit(engine.controller.snapshot).result(5)["allocator"] != "esp32":
        time.sleep(0.02)
    assert engine.submit(engine.controller.snapshot).result(5)["allocator"] == "esp32"
    engine.stop()
    engine.controller.session.disconnect()
    board.close()


def test_gui_opens_the_page_by_default_and_keeps_the_classic_window():
    parser = build_parser()
    assert not parser.parse_args(["gui"]).classic
    assert parser.parse_args(["gui", "--classic"]).classic
    args = parser.parse_args(["gui", "-t", "tcp", "--host", "10.1.2.3"])
    assert (args.transport, args.host, args.classic) == ("tcp", "10.1.2.3", False)
