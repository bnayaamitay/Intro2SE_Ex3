"""Allocator that runs on the ESP32 (or its host build) and talks the class contract.

Every contract message is sent as one line of compact JSON (``docs/06_protocol_and_esp32.md``):
the ``SimulationConfig`` once, then each ``Request`` (answered by a ``Response``) and
each ``ElevatorState`` (no answer).  Two extra text commands exist outside the
contract: ``PING`` and ``SETTINGS`` (project parameters such as the algorithm; needs
firmware 2.1.0), and ``STATS`` for diagnostics. ``EXPLAIN`` / ``SCORES`` fetch the per-car
values of a decision for a display.

Transports:
* ``TcpTransport``        - WiFi TCP socket to the ESP32 (default 192.168.4.1:5005)
* ``SubprocessTransport`` - stdin/stdout of ``build/host_dispatcher`` (same C++ code)
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import time
from abc import ABC, abstractmethod
from concurrent.futures import Future
from pathlib import Path
from typing import Callable

from ..config import Settings, SimulationConfig
from ..contract import ContractConfig, ContractError, ElevatorState, Request, Response
from .allocator import MODES, Allocator, CarScore, Decision

MIN_FIRMWARE = (2, 1, 0)        # the first version with allocation algorithm v2


class ProtocolError(RuntimeError):
    """The device answered something unexpected."""


class FirmwareOutdatedError(ProtocolError):
    """The device runs an older allocation algorithm than this program; the message says what to do."""

    def __init__(self, hello: str, fix: str = ""):
        found, needed = firmware_version(hello), ".".join(map(str, MIN_FIRMWARE))
        has = f"has old firmware ({'.'.join(map(str, found))})" if found else "has old firmware"
        super().__init__(f"The board {has}, but this program needs {needed} or newer. "
                         + (fix or "Please flash the board again: connect it with the USB cable and run "
                                   "`pio run -d firmware -e esp32c6 -t upload`."))


def firmware_version(hello: str) -> tuple[int, ...] | None:
    """The version in a ``PONG <name> <version>`` greeting, if it has one."""
    match = re.match(r"PONG \S+ (\d+)\.(\d+)\.(\d+)\b", hello)
    return tuple(int(part) for part in match.groups()) if match else None


def check_firmware(hello: str, fix: str = "") -> None:
    """Raise ``FirmwareOutdatedError`` if the greeting names a version that is too old for this program."""
    version = firmware_version(hello)
    if version is not None and version < MIN_FIRMWARE:
        raise FirmwareOutdatedError(hello, fix)


def dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def settings_message(settings: Settings, algorithm: str) -> str:
    d = settings.dispatcher
    o, k = d.objective, d.parking
    return "SETTINGS " + dumps({
        "algorithm": algorithm,
        "wait_weight": o.wait_weight, "ride_weight": o.ride_weight,
        "fairness_threshold_s": o.fairness_threshold_s, "fairness_weight": o.fairness_weight,
        "route_end_weight": o.route_end_weight, "route_end_load_weight": o.route_end_load_weight,
        "monotone_ride": d.constraints.monotone_ride,
        "parking": k.enabled, "idle_delay_s": k.idle_delay_s, "demand_window_s": k.demand_window_s,
        "lobby_prior_weight": k.lobby_prior_weight, "uniform_prior_weight": k.uniform_prior_weight,
        "unavailable_prob": k.unavailable_prob, "busy_weight": k.busy_weight, "min_gain_s": k.min_gain_s,
        "mean_weight_kg": settings.passengers.mean_weight_kg,
    })


def parse_scores(line: str) -> tuple[CarScore, ...]:
    """Parse ``SCORES {...}``; anything else (``ERR``, older firmware, a damaged line) gives ``()``."""
    if not line.startswith("SCORES "):
        return ()
    try:
        cars = json.loads(line[len("SCORES "):])["cars"]
        return tuple(CarScore(str(eid), *(None if v is None else float(v) for v in (score, marginal, board, arrival)))
                     for eid, score, marginal, board, arrival in cars)
    except (ValueError, KeyError, TypeError):
        return ()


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


class InlineExecutor:
    """Runs a job on the calling thread (the plain, blocking way of using a ``Transport``)."""

    def __init__(self, transport: Transport):
        self.transport = transport

    def submit(self, job: Callable[[Transport], object]) -> Future:
        future: Future = Future()
        try:
            future.set_result(job(self.transport))
        except Exception as exc:  # noqa: BLE001 - re-raised by ``future.result()``
            future.set_exception(exc)
        return future


class RemoteAllocator(Allocator):
    """Allocator on the board.

    With the default ``InlineExecutor`` every call blocks until the board answers (CLI, tests). With
    an executor such as ``BoardSession`` (``submit(job) -> Future`` running ``job(transport)`` on a
    worker thread) nothing blocks: ``configure``/``on_state`` are queued in order, errors are kept
    for ``take_error()``, and ``begin_request`` starts a request whose answer ``on_request`` then
    returns without waiting.
    """

    def __init__(self, settings: Settings, transport: Transport | None, algorithm: str = "mci",
                 executor=None):
        if algorithm not in MODES:
            raise ValueError(f"unknown algorithm {algorithm!r}; choose from {sorted(MODES)}")
        self.name = f"{algorithm}@esp32"
        self.settings = settings
        self.algorithm = algorithm
        self.transport = transport
        self.latencies_ms: list[float] = []
        self.history: list | None = None    # set to ``[]`` to keep the messages a new twin needs
        self.device = ""
        self.async_mode = executor is not None
        self._executor = executor if executor is not None else InlineExecutor(transport)
        self._inflight: dict[str, Future] = {}
        self._errors: list[BaseException] = []
        self._explain_sent = False          # what the board was last told (EXPLAIN 1|0)
        self._explain_ok = False            # the board understood it
        self._fire(self._handshake)

    def _handshake(self, transport: Transport) -> None:
        hello = transport.request("PING")
        if not hello.startswith("PONG"):
            raise ProtocolError(f"unexpected greeting {hello!r}")
        self.device = hello
        fix = "Rebuild the host program with `make native`." if isinstance(transport, SubprocessTransport) else ""
        check_firmware(hello, fix)
        ok = transport.request(settings_message(self.settings, self.algorithm))
        if ok == "ERR unknown settings key":
            raise FirmwareOutdatedError(hello, fix)
        if ok != "OK SETTINGS":
            raise ProtocolError(f"settings rejected: {ok!r}")

    def _fire(self, job: Callable[[Transport], object]) -> None:
        """Queue ``job``; blocking mode waits (and raises), asynchronous mode remembers the error."""
        future = self._executor.submit(job)
        if self.async_mode:
            future.add_done_callback(self._remember_error)
        else:
            future.result()

    def _remember_error(self, future: Future) -> None:
        exc = future.exception()
        if exc is not None:
            self._errors.append(exc)

    def take_error(self) -> BaseException | None:
        """The first unreported failure of a queued call (asynchronous mode), then forgets it."""
        return self._errors.pop(0) if self._errors else None

    def configure(self, config: ContractConfig) -> None:
        line = dumps(config.to_dict())

        def job(transport: Transport) -> None:
            ok = transport.request(line)
            if ok != "OK CONFIG":
                raise ProtocolError(f"config rejected: {ok!r}")
        self._fire(job)
        self._keep(config)

    def _keep(self, message: ContractConfig | Request | ElevatorState) -> None:
        if self.history is not None:
            self.history.append(message)

    def resume(self, history: list) -> None:
        """Bring a freshly connected board to the state another allocator had, then carry on."""
        self.history = list(history)
        messages = [(dumps(m.to_dict()), isinstance(m, ElevatorState)) for m in history]

        def job(transport: Transport) -> None:
            for line, is_state in messages:
                if is_state:
                    transport.send(line)
                    continue
                reply = transport.request(line)
                if reply.startswith("ERR"):
                    raise ProtocolError(f"the board refused the replay: {reply}")
        self._fire(job)

    def request_failure(self, request_id: str) -> BaseException | None:
        """Why a finished ``begin_request`` failed (``None`` if it did not)."""
        future = self._inflight.get(request_id)
        return future.exception() if future is not None and future.done() else None

    def _sync_explain(self, transport: Transport) -> None:
        """Tell the board to record scores only while somebody listens; silent if nobody ever did."""
        wanted = self.decision_sink is not None
        if wanted != self._explain_sent:
            self._explain_ok = transport.request(f"EXPLAIN {int(wanted)}") == "OK EXPLAIN"
            self._explain_sent = wanted

    def begin_request(self, req: Request) -> Future:
        """Start asking the board about ``req``; the matching ``on_request`` returns the answer."""
        line = dumps(req.to_dict())

        def job(transport: Transport) -> tuple[Response, Decision | None]:
            self._sync_explain(transport)
            t0 = time.perf_counter()
            reply = transport.request(line)
            self.latencies_ms.append((time.perf_counter() - t0) * 1000)
            response = self._parse_response(req, reply)
            if not self._explain_sent:
                return response, None
            cars = parse_scores(transport.request("SCORES")) if self._explain_ok else ()
            source = "host" if isinstance(transport, SubprocessTransport) else "esp32"
            return response, Decision(req.request_id, req.src, req.dst, self.algorithm, source,
                                      response.elevator_id, cars)
        future = self._executor.submit(job)
        self._inflight[req.request_id] = future
        return future

    def request_state(self, request_id: str) -> str:
        """``"none"`` (not started), ``"pending"`` or ``"ready"`` for a request begun with ``begin_request``."""
        future = self._inflight.get(request_id)
        return "none" if future is None else "ready" if future.done() else "pending"

    @staticmethod
    def _parse_response(req: Request, reply: str) -> Response:
        if reply.startswith("ERR"):
            raise ProtocolError(f"{req.request_id}: {reply}")
        try:
            resp = Response.from_dict(json.loads(reply))
        except (json.JSONDecodeError, ContractError) as exc:
            raise ProtocolError(f"bad Response {reply!r}: {exc}") from exc
        if resp.request_id != req.request_id:
            raise ProtocolError(f"Response for {resp.request_id}, expected {req.request_id}")
        return resp

    def on_request(self, req: Request) -> Response:
        future = self._inflight.pop(req.request_id, None) or self.begin_request(req)
        self._inflight.pop(req.request_id, None)
        response, decision = future.result()
        self._keep(req)
        if decision is not None and self.decision_sink is not None:
            self.decision_sink(decision)
        return response

    def on_state(self, state: ElevatorState) -> None:
        line = dumps(state.to_dict())
        self._keep(state)
        self._fire(lambda transport: transport.send(line))

    def stats(self) -> dict[str, int]:
        reply = self._executor.submit(lambda transport: transport.request("STATS")).result()
        if not reply.startswith("STATS"):
            raise ProtocolError(f"unexpected STATS reply {reply!r}")
        return {k: int(v) for k, v in (kv.split("=") for kv in reply.split()[1:])}

    @property
    def corrections(self) -> int:
        return self.stats()["corrections"]

    def close(self) -> None:
        self._inflight.clear()
        if not self.async_mode and self.transport is not None:
            self.transport.close()      # a shared ``BoardSession`` link is closed by its owner
