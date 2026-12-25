"""The ONE connection to the board, owned by a worker thread.

The Tk thread never touches the socket: it calls ``submit(job)`` (jobs run first-in first-out on the
worker, so the single socket is never used concurrently) and gets results back through ``post``
(the Tk loop runs the posted callbacks). The firmware serves one TCP client, so nothing else may
open a second connection to the board while the state is ``CONNECTED``.
"""

from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import Future
from enum import Enum
from typing import Callable

from ..dispatch.remote import Transport
from .discovery import AP_HOST, DEFAULT_PORT, BoardInfo, TransportFactory, _tcp_factory
from .protocol import parse_error

Job = Callable[[Transport], object]
_STOP = object()


class LinkState(Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    LOST = "lost"


class _Worker(threading.Thread):
    """Opens the socket, runs queued jobs in order, pings when idle, and cleans up when told to stop."""

    def __init__(self, session: "BoardSession", gen: int, host: str, port: int,
                 previous: "_Worker | None"):
        super().__init__(daemon=True, name=f"board-link-{gen}")
        self.session, self.gen, self.host, self.port, self.previous = session, gen, host, port, previous
        self.jobs: queue.Queue = queue.Queue()
        self.stopping = threading.Event()

    def run(self) -> None:
        s = self.session
        if self.previous is not None:
            self.previous.join(15)            # the old socket is fully closed before a new one opens
        transport: Transport | None = None
        try:
            transport, info = self._open()
            s._post_event(self.gen, "connected", info)
            self._serve(transport)
        except Exception as exc:  # noqa: BLE001 - reported to the UI, never raised in the thread
            s._post_event(self.gen, "failed" if transport is None else "lost", str(exc))
        finally:
            if transport is not None:
                transport.close()
            self._cancel_pending()

    def _open(self) -> tuple[Transport, BoardInfo]:
        s = self.session
        try:
            transport = s.transport_factory(self.host, self.port, s.timeout)
        except ConnectionError:
            raise
        except OSError as exc:
            raise ConnectionError(f"cannot reach {self.host}:{self.port} ({exc})") from exc
        try:
            t0 = time.perf_counter()
            reply = transport.request("PING")
            rtt = (time.perf_counter() - t0) * 1000
        except OSError as exc:
            transport.close()
            raise ConnectionError(f"{self.host}:{self.port} did not answer PING ({exc})") from exc
        if not reply.startswith("PONG"):
            transport.close()
            err = parse_error(reply)
            raise ConnectionError(str(err) if err else f"{self.host}:{self.port} is not an elevator board")
        return transport, BoardInfo(self.host, self.port, reply, rtt, connected=True)

    def _serve(self, transport: Transport) -> None:
        while True:
            try:
                item = self.jobs.get(timeout=self.session.heartbeat_s)
            except queue.Empty:
                item = (self._ping, None)
            if item is _STOP or self.stopping.is_set():
                if item is not _STOP:
                    self.jobs.put(item)           # handed back so cancel_pending fails its future
                return
            job, future = item
            try:
                result = job(transport)
            except Exception as exc:  # noqa: BLE001 - delivered through the future
                if future is not None:
                    future.set_exception(exc)
                if isinstance(exc, OSError):
                    raise ConnectionError(str(exc)) from exc    # the link itself is gone
            else:
                if future is not None:
                    future.set_result(result)

    def _ping(self, transport: Transport) -> None:
        t0 = time.perf_counter()
        if not transport.request("PING").startswith("PONG"):
            raise ConnectionError("the board stopped answering PING")
        self.session.rtt_ms = (time.perf_counter() - t0) * 1000

    def _cancel_pending(self) -> None:
        while True:
            try:
                item = self.jobs.get_nowait()
            except queue.Empty:
                return
            if item is not _STOP and item[1] is not None:
                item[1].set_exception(ConnectionError("the board connection was closed"))


class BoardSession:
    """State of the board link plus the worker that owns the socket. Methods are for the Tk thread."""

    def __init__(self, post: Callable[[Callable[[], None]], None], host: str = AP_HOST, port: int = DEFAULT_PORT,
                 timeout: float = 3.0, heartbeat_s: float = 2.0,
                 transport_factory: TransportFactory = _tcp_factory):
        self._post = post
        self.host, self.port, self.timeout, self.heartbeat_s = host, port, timeout, heartbeat_s
        self.transport_factory = transport_factory
        self.state = LinkState.DISCONNECTED
        self.info: BoardInfo | None = None
        self.error = ""
        self.rtt_ms = 0.0
        self._gen = 0
        self._worker: _Worker | None = None
        self._previous: _Worker | None = None     # last retired worker: the next one waits for it
        self._lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []

    # ------------------------------------------------------------ public API
    @property
    def connected(self) -> bool:
        return self.state is LinkState.CONNECTED

    def add_listener(self, callback: Callable[[], None]) -> None:
        """``callback()`` runs on the Tk thread after every state change."""
        self._listeners.append(callback)

    def connect(self, host: str, port: int = DEFAULT_PORT) -> None:
        """(Re)connect. Same address while connecting/connected is a no-op; otherwise the old link closes first."""
        if self.state in (LinkState.CONNECTED, LinkState.CONNECTING) and (host, port) == (self.host, self.port):
            return
        self._retire_worker()
        with self._lock:
            self._gen += 1
            self.host, self.port = host, port
            self.state, self.info, self.error = LinkState.CONNECTING, None, ""
            self._worker = _Worker(self, self._gen, host, port, self._previous)
            self._worker.start()
        self._notify()

    def disconnect(self) -> None:
        self._retire_worker()
        with self._lock:
            self._gen += 1                       # late results of the old link are ignored
        self.state, self.info, self.error = LinkState.DISCONNECTED, None, ""
        self._notify()

    def submit(self, job: Job) -> Future:
        """Run ``job(transport)`` on the worker thread; the future fails with ``ConnectionError`` if not linked."""
        future: Future = Future()
        with self._lock:
            worker = self._worker
            if worker is None or not worker.is_alive():
                future.set_exception(ConnectionError("not connected to the board"))
                return future
            worker.jobs.put((job, future))
        return future

    def summary(self) -> tuple[str, str]:
        """(level, text); level is one of ``ok``, ``busy``, ``off``, ``error``."""
        if self.state is LinkState.CONNECTED and self.info is not None:
            return "ok", (f"Connected to ESP32 ({self.info.device}) · {self.host} · RTT {self.rtt_ms:.1f} ms")
        if self.state is LinkState.CONNECTING:
            return "busy", f"Connecting… {self.host}:{self.port}"
        text = "Not connected – using local Python allocator"
        if self.state is LinkState.LOST:
            return "error", f"Connection to the board was lost ({self.error})"
        return ("error", f"{text}  ({self.error})") if self.error else ("off", text)

    # ------------------------------------------------------------ internals
    def _retire_worker(self) -> None:
        with self._lock:
            old, self._worker = self._worker, None
        if old is not None:
            self._previous = old
            old.stopping.set()
            old.jobs.put(_STOP)

    def _post_event(self, gen: int, kind: str, payload) -> None:
        self._post(lambda: self._apply(gen, kind, payload))

    def _apply(self, gen: int, kind: str, payload) -> None:
        if gen != self._gen:                     # stale completion of a replaced link
            return
        if kind == "connected":
            self.state, self.info, self.error, self.rtt_ms = LinkState.CONNECTED, payload, "", payload.rtt_ms
        elif kind == "failed":
            self.state, self.info, self.error = LinkState.DISCONNECTED, None, payload
        else:
            self.state, self.info, self.error = LinkState.LOST, None, payload
        self._notify()

    def _notify(self) -> None:
        for callback in list(self._listeners):
            callback()
