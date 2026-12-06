"""Dispatcher that delegates every allocation decision to the ESP32 (or its host build).

Transports:
* ``TcpTransport``        - WiFi TCP socket to the ESP32 (default 192.168.4.1:5005)
* ``SubprocessTransport`` - stdin/stdout of ``build/host_dispatcher`` (same C++ code)

Parking (traffic learning) stays on the PC side: the ESP32 is the allocation unit.
"""

from __future__ import annotations

import socket
import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path

from ..config import SimulationConfig
from ..model import Assignment, BuildingView, PassengerView
from ..protocol import MODES, ProtocolError, decode_assignment, encode_config, encode_request
from .base import Dispatcher


class Transport(ABC):
    @abstractmethod
    def request(self, line: str) -> str:
        """Send one line, return the reply line (without newline)."""

    def close(self) -> None:
        pass


class TcpTransport(Transport):
    def __init__(self, host: str, port: int, timeout: float = 2.0, retries: int = 3):
        last: Exception | None = None
        for attempt in range(retries):
            try:
                self.sock = socket.create_connection((host, port), timeout=timeout)
                break
            except OSError as exc:
                last = exc
                time.sleep(0.3 * (attempt + 1))
        else:
            raise ConnectionError(f"cannot reach ESP32 at {host}:{port}: {last}")
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(timeout)
        self._buf = b""

    def request(self, line: str) -> str:
        self.sock.sendall(line.encode("ascii") + b"\n")
        while b"\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ESP32 closed the connection")
            self._buf += chunk
        reply, self._buf = self._buf.split(b"\n", 1)
        return reply.decode("ascii").strip()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class SubprocessTransport(Transport):
    def __init__(self, binary: str | Path):
        binary = Path(binary)
        if not binary.exists():
            raise FileNotFoundError(f"{binary} not found - run `make native` first")
        self.proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, bufsize=1)

    def request(self, line: str) -> str:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        reply = self.proc.stdout.readline()
        if not reply:
            raise ConnectionError("host dispatcher exited")
        return reply.strip()

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write("QUIT\n")  # type: ignore[union-attr]
                self.proc.stdin.flush()          # type: ignore[union-attr]
                self.proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()


def make_transport(cfg: SimulationConfig, kind: str) -> Transport:
    r = cfg.remote
    if kind == "tcp":
        return TcpTransport(r.host, r.port, r.timeout_s)
    if kind == "subprocess":
        path = Path(r.native_binary)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[3] / path
        return SubprocessTransport(path)
    raise ValueError(f"unknown transport {kind!r}")


class RemoteDispatcher(Dispatcher):
    def __init__(self, cfg: SimulationConfig, transport: Transport, algorithm: str = "mci",
                 parking: bool | None = None):
        super().__init__(cfg, parking)
        if algorithm not in MODES:
            raise ValueError(f"algorithm {algorithm!r} not supported remotely")
        self.name = f"{algorithm}@esp32"
        self.algorithm = algorithm
        self.transport = transport
        self._seq = 0
        self._rr = 0
        self.latencies_ms: list[float] = []
        self.device_micros: list[int] = []
        hello = transport.request("PING")
        if not hello.startswith("PONG"):
            raise ProtocolError(f"unexpected greeting {hello!r}")
        self.device = hello
        ok = transport.request(encode_config(self.params, MODES[algorithm]))
        if ok != "OK CFG":
            raise ProtocolError(f"config rejected: {ok!r}")

    def assign(self, p: PassengerView, view: BuildingView) -> Assignment:
        self._seq += 1
        only = -1
        if self.algorithm == "round_robin":
            only = view.cars[self._rr % len(view.cars)].car_id
            self._rr += 1
        t0 = time.perf_counter()
        reply = self.transport.request(encode_request(self._seq, view, p.pid, only))
        self.latencies_ms.append((time.perf_counter() - t0) * 1000)
        ra = decode_assignment(reply)
        if ra.seq != self._seq:
            raise ProtocolError(f"reply for seq {ra.seq}, expected {self._seq}")
        self.device_micros.append(ra.micros)
        return Assignment(ra.car_id, ra.spec, ra.marginal, ra.board - p.request_time,
                          ra.arrival - p.request_time)

    def close(self) -> None:
        self.transport.close()
