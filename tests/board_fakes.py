"""Test doubles for the ESP32 link (no hardware, no real WiFi)."""

from __future__ import annotations

import json
import socket
import threading
import time

from elevator_sim.board.discovery import AP_HOST, AP_SSID, probe_board
from elevator_sim.board.host_wifi import HostWifi
from elevator_sim.contract import ContractConfig, ElevatorState, Request
from elevator_sim.dispatch.allocator import TwinAllocator
from elevator_sim.dispatch.remote import TcpTransport
from elevator_sim.web.connect import BoardAccess


class FakeBoardServer:
    """A localhost TCP server with the firmware's rules: one client at a time, ``ERR busy`` for a second one.

    ``max_active`` records the highest number of simultaneous clients (the invariant under test: 1).
    """

    def __init__(self, delay_s: float = 0.0, elevator_id: str = "E1", idle_replace_s: float = 8.0):
        self.delay_s, self.elevator_id, self.idle_replace_s = delay_s, elevator_id, idle_replace_s
        self.chooser = None                      # optional ``request dict -> elevator id``
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.lines: list[str] = []
        self.accepted = self.busy_replies = self.active = self.max_active = 0
        self._active_conn: socket.socket | None = None
        self._last_rx = 0.0
        self._lock = threading.Lock()
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with self._lock:
                silent = time.monotonic() - self._last_rx > self.idle_replace_s
                if self._active_conn is not None and not silent:
                    self.busy_replies += 1
                    conn.sendall(b"ERR busy\n")
                    conn.close()
                    continue
                if self._active_conn is not None:           # half-open peer: replace it
                    self._active_conn.close()
                self._active_conn = conn
                self._last_rx = time.monotonic()
                self.accepted += 1
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
                self._last_rx = time.monotonic()
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    reply = self._reply(line.decode())
                    if reply is not None:
                        if self.delay_s:
                            time.sleep(self.delay_s)
                        conn.sendall(reply.encode() + b"\n")
        except OSError:
            return
        finally:
            with self._lock:
                self.active -= 1
                if self._active_conn is conn:
                    self._active_conn = None
            conn.close()

    def _reply(self, text: str) -> str | None:
        self.lines.append(text)
        if text == "PING":
            return "PONG fake-board"
        if text.startswith("SETTINGS"):
            return "OK SETTINGS"
        if text == "STATS":
            return "STATS requests=0 states=0 corrections=0 errors=0 avg_us=0 max_us=0"
        if text.startswith("{"):
            d = json.loads(text)
            if "request_id" in d:
                car = self.chooser(d) if self.chooser else self.elevator_id
                return json.dumps({"request_id": d["request_id"], "elevator_id": car})
            if "building" in d:
                return "OK CONFIG"
            return None                                       # ElevatorState: no reply
        return "ERR unsupported in fake"

    def close(self) -> None:
        self.srv.close()
        with self._lock:
            if self._active_conn is not None:
                self._active_conn.close()


class Mailbox:
    """Stands in for the Tk loop: ``post`` from any thread, ``pump`` runs the callbacks on the caller."""

    def __init__(self) -> None:
        import queue
        self.q: queue.Queue = queue.Queue()

    def post(self, fn) -> None:
        self.q.put(fn)

    def pump(self, until, limit: float = 6.0) -> bool:
        import queue
        end = time.time() + limit
        while time.time() < end:
            while True:
                try:
                    self.q.get_nowait()()
                except queue.Empty:
                    break
            if until():
                return True
            time.sleep(0.01)
        return False


FAKE_NETWORKS = [
    {"ssid": "HomeNet", "rssi": -48, "ch": 6, "auth": "wpa2"},
    {"ssid": "Cafe <b>\"free\"</b>", "rssi": -63, "ch": 1, "auth": "open"},
    {"ssid": "Campus-Secure", "rssi": -70, "ch": 11, "auth": "enterprise"},
    {"ssid": "Phone hotspot", "rssi": -80, "ch": 3, "auth": "wpa2"},
]
STATION_IP = "10.0.0.7"
GOOD_PASSWORD = "right-password"


class TwinBoard(FakeBoardServer):
    """A fake board that really decides (the Python twin stands in for the firmware) and joins networks."""

    def __init__(self, settings, **kw):
        self.settings = settings
        self.allocator: TwinAllocator | None = None
        self.algorithm = "mci"
        self.joined = ""
        self.state = "idle"
        self.decided: list[str] = []
        self._scores = None
        self._explain = False
        super().__init__(**kw)

    def drop(self) -> None:
        """Cut the client's connection, as a lost Wi-Fi link would."""
        with self._lock:
            if self._active_conn is not None:
                self._active_conn.shutdown(socket.SHUT_RDWR)
                self._last_rx = 0.0

    def _reply(self, text: str) -> str | None:
        if text.startswith("WIFI"):
            self.lines.append(text)
            return self._wifi(text)
        if text.startswith("SETTINGS "):
            self.algorithm = json.loads(text[len("SETTINGS "):])["algorithm"]
        if text.startswith("EXPLAIN "):
            self.lines.append(text)
            self._explain = text.endswith("1")
            return "OK EXPLAIN"
        if text == "SCORES":
            self.lines.append(text)
            return self._scores or "ERR no scores"
        if text.startswith("{"):
            self.lines.append(text)
            return self._contract(json.loads(text))
        return super()._reply(text)

    def _wifi(self, text: str) -> str:
        if text == "WIFI SCAN":
            return "WIFI SCAN " + json.dumps(FAKE_NETWORKS)
        if text == "WIFI?":
            sta = bool(self.joined) and self.state == "idle"
            return "WIFI " + json.dumps({"mode": "sta" if sta else "ap", "state": self.state, "ssid": self.joined,
                                         "ip": STATION_IP if sta else "", "saved": False, "rssi": -50})
        if text == "WIFI AP":
            self.joined, self.state = "", "idle"
            return f"OK WIFI AP {AP_HOST}"
        wanted = json.loads(text[len("WIFI SET "):])
        ok = wanted["pass"] in (GOOD_PASSWORD, "")
        self.joined, self.state = (wanted["ssid"], "idle") if ok else ("", "failed")
        return "OK WIFI JOINING"

    def _contract(self, data: dict) -> str | None:
        if "building" in data:
            self.allocator = TwinAllocator(self.settings, self.algorithm)
            self.allocator.configure(ContractConfig.from_dict(data))
            return "OK CONFIG"
        if "request_id" in data:
            self._scores = None
            self.allocator.decision_sink = self._remember if self._explain else None
            response = self.allocator.on_request(Request.from_dict(data))
            self.decided.append(data["request_id"])
            return json.dumps(response.to_dict())
        self.allocator.on_state(ElevatorState.from_dict(data))
        return None

    def _remember(self, d) -> None:
        cars = [[c.elevator_id, c.score, c.marginal, c.board, c.arrival] for c in d.cars]
        self._scores = "SCORES " + json.dumps({"request_id": d.request_id, "mode": d.mode, "cars": cars})


class OldFirmware:
    """Answers ``PING`` and ``SETTINGS`` like firmware 2.0.0 (or like one that does not tell its version)."""
    hello = "PONG SmartElevatorESP32 2.0.0"
    flashed = False             # True: behaves like current firmware

    def _reply(self, text):
        if self.flashed:
            return super()._reply(text)
        if text == "PING":
            return self.hello
        if text.startswith("SETTINGS") and "min_gain_s" in text:
            self.lines.append(text)
            return "ERR unknown settings key"
        return super()._reply(text)


class OldBoard(OldFirmware, FakeBoardServer):
    pass


class OldTwinBoard(OldFirmware, TwinBoard):
    pass


class FakeNet(HostWifi):
    """This computer's Wi-Fi and what it can reach: the board is at 192.168.4.1 on its own hotspot and at
    ``STATION_IP`` on the network it joined."""

    def __init__(self, board: TwinBoard, ssid: str = "Office"):
        self.board, self.ssid = board, ssid
        self.switches: list[tuple[str, str]] = []
        self.refuse = 0                              # fail this many ``join`` calls
        self.opened_settings = 0

    def current_ssid(self) -> str | None:
        return self.ssid

    def join(self, ssid: str, password: str) -> None:
        self.switches.append((ssid, password))
        if self.refuse:
            self.refuse -= 1
            raise RuntimeError("Could not join")
        self.ssid = ssid

    def transport(self, host: str, port: int, timeout: float) -> TcpTransport:
        on_hotspot = host == AP_HOST and self.ssid == AP_SSID
        on_network = host == STATION_IP and self.board.joined == self.ssid
        if not (on_hotspot or on_network):
            raise ConnectionError(f"cannot reach {host}:{port}")
        return TcpTransport("127.0.0.1", self.board.port, timeout=timeout, retries=1)

    def _channel(self, host: str, port: int):
        transport = self.transport(host, port, 3.0)

        class Link:
            link_drops = True

            def request(self, line: str, timeout: float = 3.0) -> str:
                transport.sock.settimeout(timeout)
                return transport.request(line)

            def close(self) -> None:
                transport.close()
        return Link()

    def _discover(self, port, last_known, cancel, skip):
        found = []
        for host in (AP_HOST, STATION_IP):
            if host not in skip:
                try:
                    found.append(probe_board(host, port, factory=self.transport))
                except (ConnectionError, OSError):
                    pass
        return found

    def _open_settings(self) -> None:
        self.opened_settings += 1

    def access(self, store) -> BoardAccess:
        return BoardAccess(self, self.transport, self._channel, self._discover, self._open_settings, store)
