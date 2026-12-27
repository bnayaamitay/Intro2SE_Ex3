"""A board with firmware older than 2.1.0: every interface says that it must be flashed again."""

import time

import pytest

from elevator_sim.cli import main
from elevator_sim.config import SimulationConfig
from elevator_sim.dispatch.remote import (
    FirmwareOutdatedError,
    RemoteAllocator,
    TcpTransport,
    check_firmware,
    firmware_version,
)
from elevator_sim.web import connect as web_connect
from elevator_sim.web.server import make_engine

from .board_fakes import AP_HOST, AP_SSID, FakeNet, OldBoard, OldTwinBoard
from .test_web_connect import Page, cli_output, output_when_done, start_on_board

FLASH = "flash the board again"


@pytest.fixture(params=["PONG SmartElevatorESP32 2.0.0", "PONG SmartElevatorESP32"], ids=["2.0.0", "no version"])
def hello(request):
    return request.param


def test_versions():
    assert firmware_version("PONG SmartElevatorESP32 2.10.3") == (2, 10, 3)
    assert firmware_version("PONG fake-board") is None
    for good in ("PONG SmartElevatorESP32 2.1.0", "PONG SmartElevatorESP32 2.10.0", "PONG fake-board"):
        check_firmware(good)
    with pytest.raises(FirmwareOutdatedError, match=r"\(2\.0\.9\).*needs 2\.1\.0"):
        check_firmware("PONG SmartElevatorESP32 2.0.9")


def test_allocator_names_the_cure(hello):
    board = OldBoard()
    board.hello = hello
    transport = TcpTransport("127.0.0.1", board.port)
    with pytest.raises(FirmwareOutdatedError) as caught:
        RemoteAllocator(SimulationConfig.load().settings, transport)
    assert FLASH in str(caught.value) and "ERR" not in str(caught.value)
    transport.close()
    board.close()


@pytest.mark.parametrize("command", [["esp"], ["simulate", "--duration", "60", "-t", "tcp"]], ids=["esp", "simulate"])
def test_command_line_shows_one_clear_line(capsys, hello, command):
    board = OldBoard()
    board.hello = hello
    assert main([*command, "--host", "127.0.0.1", "--port", str(board.port)]) == 1
    error = capsys.readouterr().err
    assert error.startswith("error: The board has old firmware") and FLASH in error
    assert error.count("\n") == 1 and "ERR" not in error
    board.close()


@pytest.mark.parametrize("start", ["for the board", "chosen later"])
def test_web_page_says_it_and_python_decides(tmp_path, monkeypatch, hello, start):
    monkeypatch.setattr(web_connect, "RETRY_S", 0.05)
    cfg = SimulationConfig.load()
    board = OldTwinBoard(cfg.settings)
    board.hello = hello
    net = FakeNet(board, AP_SSID)
    engine = make_engine(cfg, transport="tcp" if start == "for the board" else None,
                         access=net.access(tmp_path / "board.json"))
    engine.start()

    def do(fn):
        return engine.submit(fn).result(5)

    def wait(check):
        end = time.time() + 8
        while time.time() < end:
            if check(do(engine.controller.snapshot)):
                return
            time.sleep(0.02)
        raise AssertionError(do(engine.controller.snapshot)["message"])

    try:
        if start == "chosen later":
            do(lambda: engine.wizard.command("connect", {"host": AP_HOST}))
            wait(lambda s: "esp32" in s["allocators"])
            do(lambda: engine.controller.command("allocator", "esp32"))
            if do(engine.controller.snapshot)["allocator"] == "esp32":      # only the settings reveal the age
                do(lambda: engine.controller.command("start"))
        else:
            wait(lambda s: s["message"] or s["allocator"] == "esp32")
            if do(engine.controller.snapshot)["allocator"] == "esp32":
                do(lambda: engine.controller.command("start"))
        wait(lambda s: FLASH in s["message"])
        state = do(engine.controller.snapshot)
        assert state["allocator"] == "python" and not state["down"] and "ERR" not in state["message"]
        do(lambda: engine.controller.command("call", {"src": 0, "dst": 5}))       # the page still works
        do(lambda: engine.controller.command("start"))
        wait(lambda s: s["metrics"]["waiting"] + s["metrics"]["riding"] + s["metrics"]["delivered"] == 1)
    finally:
        engine.stop()
        engine.controller.session.disconnect()
        board.close()


def test_reconnecting_to_an_old_board_keeps_the_run(tmp_path, monkeypatch, hello):
    """The link drops during a run and an old board answers instead: the Python twin finishes the run."""
    monkeypatch.setattr(web_connect, "RETRY_S", 0.05)
    page = Page(tmp_path)
    page.board.close()
    page.board = page.net.board = OldTwinBoard(page.cfg.settings)
    page.board.hello, page.board.flashed = hello, True
    page.net.ssid = AP_SSID
    try:
        page.board_op("connect", host=AP_HOST)
        page.wait(page.connected(AP_HOST))
        start_on_board(page)
        page.wait(lambda: len(page.board.decided) >= 5, seconds=30)
        page.board.flashed = False
        page.board.drop()
        page.wait(lambda: page.snap()["down"])
        page.board_op("connect", host=AP_HOST)
        page.wait(page.connected(AP_HOST))
        if hello != OldTwinBoard.hello:                     # only the settings reveal the age, on the first step
            page.sim("start")
        page.wait(lambda: FLASH in page.snap()["message"])
        assert page.snap()["allocator"] == "python" and not page.snap()["down"] and page.snap()["t"] > 0
        page.sim("start")
        assert output_when_done(page) == cli_output(page)
    finally:
        page.close()
