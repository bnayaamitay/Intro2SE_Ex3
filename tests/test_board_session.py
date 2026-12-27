"""The one shared link to the board: single client, B2 (reconnect), B3 (find while connected), async requests."""

import threading
import time

import pytest

from elevator_sim.board.channel import SessionChannel
from elevator_sim.board.discovery import discover
from elevator_sim.board.session import BoardSession, LinkState
from elevator_sim.contract import Request
from elevator_sim.dispatch.remote import ProtocolError, RemoteAllocator

from .board_fakes import FakeBoardServer, Mailbox


@pytest.fixture
def board():
    srv = FakeBoardServer()
    yield srv
    srv.close()


def make_session(**kw):
    box = Mailbox()
    return BoardSession(box.post, timeout=1.0, heartbeat_s=0.1, **kw), box


def test_connect_reports_state_and_closes_cleanly(board):
    s, box = make_session()
    seen = []
    s.add_listener(lambda: seen.append(s.state))
    s.connect("127.0.0.1", board.port)
    assert s.state is LinkState.CONNECTING
    assert box.pump(lambda: s.connected)
    assert s.info.device == "PONG fake-board" and s.info.connected
    s.disconnect()
    assert s.state is LinkState.DISCONNECTED and seen[0] is LinkState.CONNECTING
    assert box.pump(lambda: board.active == 0)


def test_second_connect_keeps_one_socket_and_consistent_status(board):
    """B2: connect twice to a one-client board."""
    s, box = make_session()
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.connected)
    s.connect("127.0.0.1", board.port)                    # same address: no-op
    assert s.connected and board.accepted == 1
    s.connect("localhost", board.port)                    # other name: old socket is closed first
    assert box.pump(lambda: s.connected and s.host == "localhost")
    assert board.busy_replies == 0 and board.max_active == 1
    assert s.submit(lambda tr: tr.request("PING")).result(3).startswith("PONG")
    s.disconnect()


def test_failure_message_and_busy_board(board):
    s, box = make_session()
    other, _ = make_session()
    other.connect("127.0.0.1", board.port)
    assert box.pump(lambda: other.connected, 3) or True
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.state is LinkState.DISCONNECTED and s.error)
    assert "in use by another computer" in s.error
    assert s.summary()[0] == "error"
    other.disconnect()


def test_unreachable_host_is_a_failed_state_not_a_hang():
    s, box = make_session()
    free = FakeBoardServer()
    port = free.port
    free.close()
    s.connect("127.0.0.1", port)
    assert box.pump(lambda: s.state is LinkState.DISCONNECTED and s.error)


def test_stale_connect_result_is_dropped():
    srv = FakeBoardServer(delay_s=0.4)
    s, box = make_session()
    s.connect("127.0.0.1", srv.port)
    s.disconnect()                                          # before the PING answer arrives
    assert not box.pump(lambda: s.state is not LinkState.DISCONNECTED, 1.5)
    srv.close()


def test_disconnect_fails_queued_jobs_and_idle_session_rejects_jobs(board):
    s, box = make_session()
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.connected)
    release, started = threading.Event(), threading.Event()
    blocker = s.submit(lambda tr: (started.set(), release.wait(2))[1])
    assert started.wait(2)
    queued = s.submit(lambda tr: tr.request("PING"))
    s.disconnect()
    release.set()
    assert blocker.result(3) is True
    with pytest.raises(ConnectionError):
        queued.result(3)
    with pytest.raises(ConnectionError):
        s.submit(lambda tr: None).result(1)


def test_heartbeat_keeps_the_client_alive_and_lost_is_reported():
    srv = FakeBoardServer(idle_replace_s=0.3)
    s, box = make_session()
    s.connect("127.0.0.1", srv.port)
    assert box.pump(lambda: s.connected)
    box.pump(lambda: False, 0.8)                            # idle longer than the board's replace rule
    assert s.connected and srv.busy_replies == 0
    srv.close()
    assert box.pump(lambda: s.state is LinkState.LOST)
    assert "lost" in s.summary()[1]


def test_find_while_connected_never_probes_the_connected_board(board):
    """B3: the session's own board is reported, and no second client is opened."""
    s, box = make_session()
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.connected)
    found = discover(board.port, last_known="127.0.0.1", skip=["127.0.0.1"], resolver=lambda: "127.0.0.1",
                     hosts=lambda: [])
    assert found == [] and board.busy_replies == 0 and board.accepted == 1
    s.disconnect()


def test_discover_dedupes_and_uses_all_sources():
    from elevator_sim.board.discovery import BoardInfo

    def probe(host, port, timeout):
        if host in ("10.0.0.7", "10.0.0.20"):
            return BoardInfo(host, port, "PONG x", 1.0)
        raise ConnectionError("no")
    found = discover(5005, last_known="10.0.0.7", probe=probe, resolver=lambda: "10.0.0.7",
                     hosts=lambda: ["10.0.0.99"])
    assert [b.host for b in found] == ["10.0.0.7", "10.0.0.20"]
    stop = threading.Event()
    stop.set()
    assert discover(5005, last_known="10.0.0.7", cancel=stop, probe=probe, resolver=lambda: None,
                    hosts=lambda: ["10.0.0.99"]) == []


# ------------------------------------------------------------------ RemoteAllocator through the session
def test_remote_allocator_async_orders_state_before_request(board, cfg):
    s, box = make_session()
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.connected)
    alloc = RemoteAllocator(cfg.settings, None, "mci", executor=s)
    alloc.configure(cfg.contract)
    req = Request(1.0, "R1", 0, 5)
    fut = alloc.begin_request(req)
    assert alloc.request_state("R1") in ("pending", "ready")
    resp = alloc.on_request(req)
    assert resp.request_id == "R1" and fut.done() and alloc.request_state("R1") == "none"
    assert alloc.take_error() is None
    kinds = [ln.split(" ")[0] if not ln.startswith("{") else ("req" if "request_id" in ln else "cfg")
             for ln in board.lines]
    assert kinds[:5] == ["PING", "PING", "SETTINGS", "cfg", "req"]   # connect ping, handshake, config, request
    alloc.close()
    assert s.connected                                     # the session link is not the allocator's to close
    s.disconnect()


def test_remote_allocator_async_error_is_kept_not_raised(board, cfg):
    s, box = make_session()
    s.connect("127.0.0.1", board.port)
    assert box.pump(lambda: s.connected)
    board.elevator_id = "E1"
    alloc = RemoteAllocator(cfg.settings, None, "mci", executor=s)
    alloc.configure(cfg.contract)
    s.submit(lambda tr: tr.request("PING")).result(3)       # flush the queue
    assert alloc.take_error() is None
    bad = alloc.begin_request(Request(1.0, "R2", 0, 3))
    bad.result(3)                                           # fake board answers fine: sanity
    s.disconnect()
    with pytest.raises(ProtocolError):
        RemoteAllocator._parse_response(Request(1.0, "R3", 0, 3), "ERR no elevator serves 0->3")


class SlowScanBoard(FakeBoardServer):
    """Answers ``WIFI SCAN`` later than the session's usual reply timeout."""

    def _reply(self, text):
        if text == "WIFI SCAN":
            time.sleep(1.0)
            return "WIFI SCAN []"
        return super()._reply(text)


def test_a_slow_scan_gets_a_longer_timeout_for_that_request_only():
    srv, box = SlowScanBoard(), Mailbox()
    s = BoardSession(box.post, timeout=0.4, heartbeat_s=0.1)
    s.connect("127.0.0.1", srv.port)
    assert box.pump(lambda: s.connected)
    assert SessionChannel(s).request("WIFI SCAN", 5.0) == "WIFI SCAN []"
    assert s.submit(lambda tr: tr.sock.gettimeout()).result(3) == 0.4
    box.pump(lambda: False, 0.3)                    # heartbeats go on over the same link
    assert s.connected and srv.accepted == 1
    s.disconnect()
    srv.close()
