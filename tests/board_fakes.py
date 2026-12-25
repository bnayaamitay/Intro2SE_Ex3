"""Test doubles for the ESP32 link (no hardware, no real WiFi)."""

from __future__ import annotations

import json
import socket
import threading
import time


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
