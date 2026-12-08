"""Allocator that runs on the ESP32 (or its host build) and talks the class contract.

Every contract message is sent as one line of compact JSON (``docs/06_protocol_and_esp32.md``):
the ``SimulationConfig`` once, then each ``Request`` (answered by a ``Response``) and
each ``ElevatorState`` (no answer).  Two extra text commands exist outside the
contract: ``PING`` and ``SETTINGS`` (project parameters such as the algorithm), and
``STATS`` for diagnostics.

Transports:
* ``TcpTransport``        - WiFi TCP socket to the ESP32 (default 192.168.4.1:5005)
* ``SubprocessTransport`` - stdin/stdout of ``build/host_dispatcher`` (same C++ code)
"""

from __future__ import annotations

import json
import socket
import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path

from ..config import Settings, SimulationConfig
from ..contract import ContractConfig, ContractError, ElevatorState, Request, Response
from .allocator import MODES, Allocator


class ProtocolError(RuntimeError):
    """The device answered something unexpected."""


def dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def settings_message(settings: Settings, algorithm: str) -> str:
    d = settings.dispatcher
    o, k = d.objective, d.parking
    return "SETTINGS " + dumps({
        "algorithm": algorithm,
        "wait_weight": o.wait_weight, "ride_weight": o.ride_weight,
        "fairness_threshold_s": o.fairness_threshold_s, "fairness_weight": o.fairness_weight,
        "route_end_weight": o.route_end_weight, "monotone_ride": d.constraints.monotone_ride,
        "parking": k.enabled, "idle_delay_s": k.idle_delay_s, "demand_window_s": k.demand_window_s,
        "lobby_prior_weight": k.lobby_prior_weight, "mean_weight_kg": settings.passengers.mean_weight_kg,
    })


class Transport(ABC):
    @abstractmethod
    def send(self, line: str) -> None:
        """Send one line (no reply expected)."""

    @abstractmethod
    def receive(self) -> str:
        """Read one reply line (without newline)."""

    def request(self, line: str) -> str:
        self.send(line)
        return self.receive()

    def close(self) -> None:
        pass


class TcpTransport(Transport):
    def __init__(self, host: str, port: int, timeout: float = 3.0, retries: int = 3):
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

    def send(self, line: str) -> None:
        self.sock.sendall(line.encode("utf-8") + b"\n")

    def receive(self) -> str:
        while b"\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ESP32 closed the connection")
            self._buf += chunk
        reply, self._buf = self._buf.split(b"\n", 1)
        return reply.decode("utf-8").strip()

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
                                     text=True, bufsize=1, encoding="utf-8")

    def send(self, line: str) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def receive(self) -> str:
        assert self.proc.stdout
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


class RemoteAllocator(Allocator):
    def __init__(self, settings: Settings, transport: Transport, algorithm: str = "mci"):
        if algorithm not in MODES:
            raise ValueError(f"unknown algorithm {algorithm!r}; choose from {sorted(MODES)}")
        self.name = f"{algorithm}@esp32"
        self.settings = settings
        self.algorithm = algorithm
        self.transport = transport
        self.latencies_ms: list[float] = []
        hello = transport.request("PING")
        if not hello.startswith("PONG"):
            raise ProtocolError(f"unexpected greeting {hello!r}")
        self.device = hello
        ok = transport.request(settings_message(settings, algorithm))
        if ok != "OK SETTINGS":
            raise ProtocolError(f"settings rejected: {ok!r}")

    def configure(self, config: ContractConfig) -> None:
        ok = self.transport.request(dumps(config.to_dict()))
        if ok != "OK CONFIG":
            raise ProtocolError(f"config rejected: {ok!r}")

    def on_request(self, req: Request) -> Response:
        t0 = time.perf_counter()
        reply = self.transport.request(dumps(req.to_dict()))
        self.latencies_ms.append((time.perf_counter() - t0) * 1000)
        if reply.startswith("ERR"):
            raise ProtocolError(f"{req.request_id}: {reply}")
        try:
            resp = Response.from_dict(json.loads(reply))
        except (json.JSONDecodeError, ContractError) as exc:
            raise ProtocolError(f"bad Response {reply!r}: {exc}") from exc
        if resp.request_id != req.request_id:
            raise ProtocolError(f"Response for {resp.request_id}, expected {req.request_id}")
        return resp

    def on_state(self, state: ElevatorState) -> None:
        self.transport.send(dumps(state.to_dict()))

    def stats(self) -> dict[str, int]:
        reply = self.transport.request("STATS")
        if not reply.startswith("STATS"):
            raise ProtocolError(f"unexpected STATS reply {reply!r}")
        return {k: int(v) for k, v in (kv.split("=") for kv in reply.split()[1:])}

    @property
    def corrections(self) -> int:
        return self.stats()["corrections"]

    def close(self) -> None:
        self.transport.close()
