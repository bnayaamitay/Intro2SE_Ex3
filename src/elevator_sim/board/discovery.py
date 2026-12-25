"""Finding the board on a network: last known address, mDNS name, then a /24 scan (all in parallel).

Scanning only opens short TCP connections; nothing here changes the computer's network settings.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from ..dispatch.remote import TcpTransport, Transport

DEFAULT_PORT = 5005
AP_SSID = "SmartElevator-ESP32"
AP_PASSWORD = "elevator123"
AP_HOST = "192.168.4.1"
MDNS_NAME = "smartelevator.local"
MAX_SUBNETS = 3

TransportFactory = Callable[[str, int, float], Transport]


@dataclass(frozen=True)
class BoardInfo:
    """A board that answered ``PING``; ``connected`` marks the board the session is already using."""
    host: str
    port: int
    device: str
    rtt_ms: float
    connected: bool = False


def _tcp_factory(host: str, port: int, timeout: float) -> Transport:
    return TcpTransport(host, port, timeout=timeout, retries=1)


def probe_board(host: str, port: int = DEFAULT_PORT, timeout: float = 1.0,
                factory: TransportFactory = _tcp_factory) -> BoardInfo:
    """Connect, send ``PING`` and return the device greeting; raises ``ConnectionError``."""
    try:
        transport = factory(host, port, timeout)
    except ConnectionError:
        raise
    except OSError as exc:
        raise ConnectionError(f"cannot reach {host}:{port} ({exc})") from exc
    try:
        t0 = time.perf_counter()
        reply = transport.request("PING")
        rtt = (time.perf_counter() - t0) * 1000
    except OSError as exc:
        raise ConnectionError(f"{host}:{port} did not answer PING ({exc})") from exc
    finally:
        transport.close()
    if not reply.startswith("PONG"):
        raise ConnectionError(f"{host}:{port} is not an elevator board (answered {reply[:40]!r})")
    return BoardInfo(host, port, reply, rtt)


def local_ipv4() -> str:
    """This computer's LAN address (a UDP 'connect' sends no packet)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError as exc:
            raise ConnectionError("this computer is not on a network") from exc


def local_ipv4s() -> list[str]:
    """Private non-loopback addresses of this computer (default route first), at most ``MAX_SUBNETS`` /24s."""
    found: list[str] = []
    try:
        found.append(local_ipv4())
    except ConnectionError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        addr = ipaddress.ip_address(ip)
        same = any(addr in ipaddress.ip_network(f"{o}/24", strict=False) for o in out)
        if addr.is_private and not addr.is_loopback and not same:
            out.append(ip)
    return out[:MAX_SUBNETS]


def subnet_hosts(ip: str) -> list[str]:
    """Every other address of the /24 that contains ``ip``."""
    net = ipaddress.ip_network(f"{ip}/24", strict=False)
    return [str(h) for h in net.hosts() if str(h) != ip]


def scan_subnet(hosts: Iterable[str], port: int = DEFAULT_PORT, timeout: float = 0.5, workers: int = 64,
                probe: Callable[..., BoardInfo] = probe_board,
                cancel: threading.Event | None = None) -> list[BoardInfo]:
    """Probe all ``hosts`` in parallel; return the boards that answered, sorted by address."""
    def one(host: str) -> BoardInfo | None:
        if cancel is not None and cancel.is_set():
            return None
        try:
            return probe(host, port, timeout)
        except (ConnectionError, OSError):
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = [b for b in pool.map(one, hosts) if b is not None]
    return sorted(found, key=lambda b: ipaddress.ip_address(b.host))


def resolve_mdns(name: str = MDNS_NAME, timeout: float = 2.0) -> str | None:
    """Resolve the board's mDNS name with the system resolver (macOS and most Linux/Windows do ``.local``)."""
    result: list[str] = []

    def lookup() -> None:
        try:
            result.append(socket.getaddrinfo(name, None, socket.AF_INET)[0][4][0])
        except OSError:
            pass

    t = threading.Thread(target=lookup, daemon=True)
    t.start()
    t.join(timeout)
    return result[0] if result else None


def discover(port: int = DEFAULT_PORT, last_known: str | None = None, cancel: threading.Event | None = None,
             skip: Iterable[str] = (), probe: Callable[..., BoardInfo] = probe_board,
             resolver: Callable[[], str | None] = resolve_mdns,
             hosts: Callable[[], list[str]] | None = None) -> list[BoardInfo]:
    """Last known address, mDNS name and a /24 scan, run in parallel and de-duplicated by address.

    ``skip`` lists addresses that must not be probed (the board the session is already connected to).
    """
    skipped = set(skip)
    cancelled = cancel.is_set if cancel is not None else (lambda: False)

    def single(host: str | None) -> list[BoardInfo]:
        if not host or host in skipped or cancelled():
            return []
        try:
            return [probe(host, port, 1.0)]
        except (ConnectionError, OSError):
            return []

    def scan() -> list[BoardInfo]:
        ips = (hosts or local_ipv4s)()
        targets = [h for ip in ips for h in subnet_hosts(ip) if h not in skipped]
        return scan_subnet(targets, port, probe=probe, cancel=cancel)

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(single, last_known), pool.submit(lambda: single(resolver())), pool.submit(scan)]
        boards = [b for j in jobs for b in j.result()]
    unique = {b.host: b for b in boards}
    return sorted(unique.values(), key=lambda b: ipaddress.ip_address(b.host))


# --------------------------------------------------------------------------- last known address
def default_store_path() -> Path:
    return Path.home() / ".elevator_sim" / "board.json"


def load_last_known(path: Path | None = None) -> str | None:
    try:
        return json.loads((path or default_store_path()).read_text(encoding="utf-8")).get("host")
    except (OSError, ValueError, AttributeError):
        return None


def save_last_known(host: str, path: Path | None = None) -> None:
    """Remember the board's address (best effort: a read-only home folder is not an error)."""
    target = path or default_store_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"host": host}), encoding="utf-8")
    except OSError:
        pass
