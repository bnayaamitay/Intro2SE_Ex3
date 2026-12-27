"""Board discovery helpers, the Tk mailbox, CSV replay and the connect presenter (no display needed)."""

import errno
import threading
from pathlib import Path

import pytest

from elevator_sim.board.discovery import BoardInfo, probe_board, scan_subnet, subnet_hosts
from elevator_sim.dispatch.remote import Transport
from elevator_sim.gui.connect_presenter import ConnectPresenter
from elevator_sim.gui.connection import ReplayError, UiQueue, load_replay

ROOT = Path(__file__).resolve().parents[1]


class FakeTransport(Transport):
    def __init__(self, reply: str = "PONG esp32-test"):
        self.reply, self.closed = reply, False

    def send(self, line: str) -> None:
        self.line = line

    def receive(self) -> str:
        return self.reply

    def close(self) -> None:
        self.closed = True


def test_probe_board_reads_pong_and_closes():
    t = FakeTransport()
    info = probe_board("10.0.0.5", 5005, factory=lambda h, p, to: t)
    assert info.device == "PONG esp32-test" and info.host == "10.0.0.5" and info.rtt_ms >= 0
    assert t.line == "PING" and t.closed


def test_probe_board_rejects_other_services_and_unreachable_hosts():
    with pytest.raises(ConnectionError, match="not an elevator board"):
        probe_board("h", factory=lambda h, p, to: FakeTransport("HTTP/1.1 400"))

    def refuse(h, p, to):
        raise OSError("refused")
    with pytest.raises(ConnectionError, match="cannot reach"):
        probe_board("h", factory=refuse)


def test_subnet_hosts_is_the_other_253_addresses():
    hosts = subnet_hosts("10.0.0.77")
    assert len(hosts) == 253 and "10.0.0.77" not in hosts
    assert hosts[0] == "10.0.0.1" and hosts[-1] == "10.0.0.254"


def test_scan_subnet_finds_only_answering_boards_sorted():
    def fake_probe(host, port, timeout):
        if host in ("10.0.0.20", "10.0.0.3"):
            return BoardInfo(host, port, "PONG x", 1.0)
        raise ConnectionError("closed")
    found = scan_subnet(subnet_hosts("10.0.0.9"), probe=fake_probe)
    assert [b.host for b in found] == ["10.0.0.3", "10.0.0.20"]


def test_scan_subnet_honours_cancel():
    stop = threading.Event()
    stop.set()
    calls = []
    assert scan_subnet(["1.1.1.1"], probe=lambda *a: calls.append(a), cancel=stop) == []
    assert not calls


def test_ui_queue_delivers_results_and_errors_on_poll():
    q, got = UiQueue(), []
    q.submit(lambda: 41 + 1, lambda r, e: got.append((r, e)))

    def boom():
        raise RuntimeError("nope")
    q.submit(boom, lambda r, e: got.append((r, e)))
    for _ in range(100):
        q.poll()
        if len(got) == 2:
            break
        threading.Event().wait(0.01)
    assert (42, None) in got
    assert any(isinstance(e, RuntimeError) for _, e in got)


def test_load_replay_reads_the_challenge_file():
    reqs = load_replay(str(ROOT / "challenge" / "requests.morning.csv"), list(range(-2, 21)))
    assert reqs and reqs[0].request_id == "R1"


def test_load_replay_friendly_errors(tmp_path):
    floors = list(range(0, 10))
    with pytest.raises(ReplayError, match="not found"):
        load_replay(str(tmp_path / "missing.csv"), floors)
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(ReplayError, match="request_id,time_s,src,dst"):
        load_replay(str(bad), floors)
    empty = tmp_path / "empty.csv"
    empty.write_text("request_id,time_s,src,dst\n")
    with pytest.raises(ReplayError, match="no requests"):
        load_replay(str(empty), floors)
    outside = tmp_path / "outside.csv"
    outside.write_text("request_id,time_s,src,dst\nR1,1,0,99\n")
    with pytest.raises(ReplayError, match="outside the building"):
        load_replay(str(outside), floors)
    binary = tmp_path / "bin.csv"
    binary.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(ReplayError):
        load_replay(str(binary), floors)


# ------------------------------------------------------------------ presenter (no Tk)
class FakeView:
    def __init__(self):
        self.status, self.busy_log, self.boards, self.hotspot, self.networks = [], [], None, False, None

    def show_status(self, text, level):
        self.status.append((level, text))

    def set_busy(self, busy):
        self.busy_log.append(busy)

    def show_boards(self, boards):
        self.boards = boards

    def show_hotspot_card(self):
        self.hotspot = True

    def show_networks(self, networks):
        self.networks = networks


class FakeSession:
    host, port, connected, info = "192.168.4.1", 5005, False, None

    def __init__(self):
        self.calls = []

    def connect(self, host, port):
        self.calls.append(("connect", host, port))

    def disconnect(self):
        self.calls.append(("disconnect",))


class FakeProvisioner:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.channels = result, error, []
        self.gate, self.reopen = None, None

    def join_network(self, channel, ssid, password, on_progress, reopen=None):
        self.channels.append(channel)
        self.reopen = reopen
        if self.gate is not None:
            self.gate.wait(3)
        on_progress("joining")
        if self.error:
            raise self.error
        return self.result

    def start_hotspot(self, channel):
        self.channels.append(channel)
        return "192.168.4.1"

    def scan_networks(self, channel):
        self.channels.append(channel)
        if self.error:
            raise self.error
        return self.result


def drive(ui, until, limit=3.0):
    import time
    end = time.time() + limit
    while time.time() < end:
        ui.poll()
        if until():
            return True
        time.sleep(0.01)
    return False


class NullChannel:
    def request(self, line, timeout=3.0):
        raise AssertionError("the fake provisioner never talks to the channel")

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _no_real_sockets(monkeypatch):
    from elevator_sim.gui import connect_presenter as cp
    monkeypatch.setattr(cp, "TcpChannel", lambda host, port: NullChannel())


class FakePort:
    """Opening reboots the board: the first line read is the firmware's ``[boot] ... ready``."""

    def __init__(self):
        self.closed = False

    def readline(self):
        return b"[boot] Smart Elevator Dispatcher 2.0.0 ready\n"

    def close(self):
        self.closed = True


def make_presenter(provisioner=None, session=None, ports=(), opened=None):
    ui, view, session = UiQueue(), FakeView(), session or FakeSession()

    def open_port(path):
        port = FakePort()
        if opened is not None:
            opened.append(port)
        return port
    presenter = ConnectPresenter(session, provisioner or FakeProvisioner(), None, ui, view, 5005,
                                 list_ports=lambda: list(ports), open_port=open_port)
    return presenter, view, session, ui


def test_join_wifi_validates_then_connects_to_the_new_address():
    board = BoardInfo("10.0.0.9", 5005, "PONG x", 2.0)
    presenter, view, session, ui = make_presenter(FakeProvisioner(board))
    presenter.join_wifi("Home", "short", via_usb=False)
    assert view.status[-1][0] == "error" and not presenter.busy
    presenter.join_wifi("Home", "longenough1", via_usb=False)
    assert presenter.busy and drive(ui, lambda: ("connect", "10.0.0.9", 5005) in session.calls)
    assert view.busy_log[0] is True and view.busy_log[-1] is False
    assert any("joining" in t for _, t in view.status)


def test_failures_become_messages_and_closing_drops_late_results():
    from elevator_sim.board.protocol import BoardError
    presenter, view, _s, ui = make_presenter(FakeProvisioner(error=BoardError("join-failed")))
    presenter.join_wifi("Home", "longenough1", via_usb=False)
    assert drive(ui, lambda: not presenter.busy)
    assert view.status[-1][0] == "error" and "hotspot" in view.status[-1][1]
    presenter, view, session, ui = make_presenter(FakeProvisioner(BoardInfo("10.0.0.9", 5005, "PONG", 1.0)))
    presenter.join_wifi("Home", "longenough1", via_usb=False)
    presenter.close()                                   # dialog closed while the work runs (B7)
    drive(ui, lambda: not presenter.busy)
    assert session.calls == []


def test_find_is_cancellable_and_reports_the_connected_board(monkeypatch):
    from elevator_sim.gui import connect_presenter as cp
    seen = {}

    def fake_discover(port, last_known, cancel, skip):
        seen.update(skip=list(skip), cancel=cancel)
        return []
    monkeypatch.setattr(cp, "discover", fake_discover)
    session = FakeSession()
    session.connected, session.info = True, BoardInfo("10.0.0.9", 5005, "PONG x", 2.0, connected=True)
    presenter, view, _s, ui = make_presenter(session=session)
    presenter.find()
    assert drive(ui, lambda: view.boards is not None)
    assert [b.host for b in view.boards] == ["10.0.0.9"] and view.boards[0].connected     # B3, never "no board"
    assert seen["skip"] == ["10.0.0.9"] and "Found 1" in view.status[-1][1]
    presenter.close()
    assert seen["cancel"].is_set()


def test_channel_choice_usb_session_or_hotspot_tcp():
    from elevator_sim.board.channel import SerialChannel, SessionChannel
    presenter, *_ = make_presenter(ports=["/dev/cu.usbmodem1"])
    assert isinstance(presenter._channel(True), SerialChannel)
    with pytest.raises(ConnectionError, match="No USB board"):
        make_presenter()[0]._channel(True)
    session = FakeSession()
    session.connected = True
    assert isinstance(make_presenter(session=session)[0]._channel(False), SessionChannel)
    assert isinstance(make_presenter()[0]._channel(False), NullChannel)      # no session: a fresh socket


def test_cancel_frees_the_window_and_drops_the_late_result():
    import threading
    gate = threading.Event()
    provisioner = FakeProvisioner(BoardInfo("10.0.0.9", 5005, "PONG", 1.0))
    provisioner.gate = gate
    presenter, view, session, ui = make_presenter(provisioner)
    presenter.cancel()                                   # nothing running: harmless
    assert view.busy_log == []
    presenter.join_wifi("Home", "longenough1", via_usb=False)
    assert presenter.busy
    presenter.cancel()
    assert not presenter.busy and view.busy_log == [True, False] and view.status[-1] == ("off", "Cancelled.")
    gate.set()
    drive(ui, lambda: False, limit=0.3)                  # the abandoned join finishes; nothing happens
    assert session.calls == [] and view.busy_log == [True, False]


def test_hotspot_join_gets_a_reopen_and_usb_join_does_not():
    wifi, usb = FakeProvisioner(BoardInfo("10.0.0.9", 5005, "PONG", 1.0)), FakeProvisioner(
        BoardInfo("10.0.0.9", 5005, "PONG", 1.0))
    presenter, _v, _s, ui = make_presenter(wifi)
    presenter.join_wifi("Home", "longenough1", via_usb=False)
    assert drive(ui, lambda: not presenter.busy) and wifi.reopen is not None
    presenter, _v, _s, ui = make_presenter(usb, ports=["/dev/cu.usbmodem1"])
    presenter.join_wifi("Home", "longenough1", via_usb=True)
    assert drive(ui, lambda: not presenter.busy) and usb.reopen is None


# ------------------------------------------------------------------ scan (presenter, no Tk)
@pytest.fixture
def pyserial_installed(monkeypatch):
    from elevator_sim.gui import connect_presenter as cp
    monkeypatch.setattr(cp, "serial_available", lambda: True)


def test_network_choice_rules_and_labels():
    from elevator_sim.board.protocol import ScanNetwork
    from elevator_sim.gui.connect_presenter import network_choice, network_label, signal_text
    secured = ScanNetwork("Home", -50, 6, "wpa2")
    open_net = ScanNetwork("Cafe", -70, 1, "open")
    corp = ScanNetwork("Campus", -60, 11, "enterprise")
    assert network_choice(secured).needs_password and network_choice(secured).joinable
    assert not network_choice(open_net).needs_password and network_choice(open_net).joinable
    assert not network_choice(corp).joinable and "username" in network_choice(corp).note
    assert not network_choice(None).joinable
    assert signal_text(secured) == "▂▄▆█" and signal_text(open_net) == "▂▄··"
    assert "🔒" in network_label(secured) and "🔒" not in network_label(open_net)
    assert "not supported" in network_label(corp)


def test_scan_runs_off_the_ui_thread_and_shows_networks(pyserial_installed):
    from elevator_sim.board.protocol import ScanNetwork
    nets = [ScanNetwork("ה-iPhone של ניסים בעז", -40, 6, "wpa2")]
    prov = FakeProvisioner(result=nets)
    presenter, view, _session, ui = make_presenter(prov, ports=["/dev/cu.usbmodem1"])
    assert presenter.scan_available()
    presenter.scan()
    assert drive(ui, lambda: view.networks is not None)
    assert view.networks == nets and view.status[-1][0] == "ok"
    assert view.busy_log == [True, False]


def test_scan_reports_empty_list_and_errors(pyserial_installed, monkeypatch):
    from elevator_sim.board.protocol import BoardError
    presenter, view, _s, ui = make_presenter(FakeProvisioner(result=[]), ports=["/dev/cu.usbmodem1"])
    presenter.scan()
    assert drive(ui, lambda: view.networks == [])
    assert view.status[-1][0] == "error" and "no 2.4 GHz" in view.status[-1][1]
    monkeypatch.setattr("elevator_sim.gui.connect_presenter.SCAN_BUSY_WAIT_S", 0)
    presenter, view, _s, ui = make_presenter(FakeProvisioner(error=BoardError("busy")), ports=["/dev/cu.usbmodem1"])
    presenter.scan()
    assert drive(ui, lambda: view.status[-1][0] == "error")
    assert "another computer" in view.status[-1][1] and view.networks is None


def test_scan_without_a_reachable_board_gives_a_hint_and_is_not_automatic():
    presenter, view, _s, ui = make_presenter(FakeProvisioner(error=ConnectionError("refused")))
    assert not presenter.scan_available()
    presenter.scan()
    assert drive(ui, lambda: view.status[-1][0] == "error")
    assert "USB" in view.status[-1][1] and "hotspot" in view.status[-1][1]


def test_scan_prefers_usb_then_the_live_session(pyserial_installed):
    presenter, _v, session, ui = make_presenter(FakeProvisioner(result=[]), ports=["/dev/cu.usbmodem1"])
    presenter.scan()
    drive(ui, lambda: not presenter.busy)
    assert presenter.provisioner.channels[0].__class__.__name__ == "SerialChannel"
    session.connected = True
    presenter2, _v2, _s2, ui2 = make_presenter(FakeProvisioner(result=[]), session=session)
    presenter2.scan()
    drive(ui2, lambda: not presenter2.busy)
    assert presenter2.provisioner.channels[0].__class__.__name__ == "SessionChannel"


def test_usb_link_is_opened_once_and_reused_until_the_window_closes(pyserial_installed):
    opened = []
    presenter, _v, _s, ui = make_presenter(FakeProvisioner(result=[]), ports=["/dev/cu.usbmodem1"], opened=opened)
    for action in (presenter.scan, lambda: presenter.start_hotspot(True), presenter.scan):
        action()
        assert drive(ui, lambda: not presenter.busy)
    assert len(opened) == 1 and not opened[0].closed        # one open = one board reboot
    assert len({id(c) for c in presenter.provisioner.channels}) == 1
    presenter.close()
    assert opened[0].closed


def test_scan_retries_on_busy_and_says_so(pyserial_installed, monkeypatch):
    from elevator_sim.board.protocol import BoardError, ScanNetwork
    monkeypatch.setattr("elevator_sim.gui.connect_presenter.SCAN_BUSY_WAIT_S", 0)
    answers = [BoardError("busy"), BoardError("busy"), [ScanNetwork("Home", -50, 6, "wpa2")]]

    class Flaky(FakeProvisioner):
        def scan_networks(self, channel):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
    presenter, view, _s, ui = make_presenter(Flaky(result=[]), ports=["/dev/cu.usbmodem1"])
    presenter.scan()
    assert drive(ui, lambda: view.networks is not None)
    assert [n.ssid for n in view.networks] == ["Home"]
    assert any("busy, retrying" in t for _, t in view.status)


@pytest.mark.parametrize("error", [TimeoutError(), TimeoutError("timed out"),
                                   TimeoutError(errno.ETIMEDOUT, "Operation timed out")])
def test_a_bare_timeout_says_the_board_did_not_answer(error):
    assert ConnectPresenter._message(error) == "The board did not answer."


def test_our_own_timeout_message_is_kept():
    text = "The board did not finish joining the network in time."
    assert ConnectPresenter._message(TimeoutError(text)) == text
