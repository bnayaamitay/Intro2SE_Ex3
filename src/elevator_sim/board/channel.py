"""Request/reply channels to the board used for setup: TCP, USB serial, or the shared session link."""

from __future__ import annotations

import glob
import time
from typing import Callable, Protocol

from ..dispatch.remote import TcpTransport, Transport


class Channel(Protocol):
    """One text line out, one reply line back."""

    def request(self, line: str, timeout: float = 3.0) -> str: ...

    def close(self) -> None: ...


class TcpChannel:
    """A fresh TCP connection (only used when the shared session is not connected)."""

    link_drops = True        # the board leaves its hotspot while joining a network, so the link may die

    def __init__(self, host: str, port: int, timeout: float = 3.0):
        self._tr = TcpTransport(host, port, timeout=timeout, retries=1)

    def request(self, line: str, timeout: float = 3.0) -> str:
        self._tr.sock.settimeout(timeout)
        return self._tr.request(line)

    def close(self) -> None:
        self._tr.close()


class SessionChannel:
    """Sends through the already connected ``BoardSession`` so the board never sees a second client.

    Blocking: call it from a helper thread, never from the Tk thread.
    """

    link_drops = True

    def __init__(self, session):
        self._session = session

    def request(self, line: str, timeout: float = 3.0) -> str:
        def job(transport: Transport) -> str:
            with transport.reply_timeout(timeout):      # this request only, e.g. a slow WiFi scan
                return transport.request(line)
        return self._session.submit(job).result(timeout + 1)

    def close(self) -> None:
        pass


REPLY_PREFIXES = ("PONG", "OK", "ERR", "WIFI", "STATS", "{")
BOOT_WAIT_S = 4.0


def is_protocol_reply(text: str) -> bool:
    """True for a protocol reply line; ROM banner and ``[log]`` lines are not replies."""
    return text.startswith(REPLY_PREFIXES)


class SerialChannel:
    """USB serial to the board.

    Opening the port reboots the ESP32-C6 on macOS even with DTR/RTS low: the ROM prints its banner
    (``ESP-ROM:...``, ``rst:...``, ``load:...``) and the firmware then logs ``[boot] ... ready``. The
    constructor waits for that line (``boot_wait`` seconds; none means no reboot happened), and
    ``request`` accepts only protocol replies (``PONG``, ``OK``, ``ERR``, ``WIFI``, ``STATS``, JSON), so
    ROM and log lines are never taken for an answer.

    DTR/RTS are set low BEFORE the port opens and never touched again: toggling them resets the
    ESP32-C6 into its ROM download mode.
    """

    link_drops = False       # a cable never drops while the board joins WiFi: a timeout is a real error

    def __init__(self, opener: Callable[[], object], boot_wait: float = BOOT_WAIT_S):
        self._port = opener()
        self._wait_for_boot(boot_wait)

    def _wait_for_boot(self, boot_wait: float) -> None:
        deadline = time.monotonic() + boot_wait
        while time.monotonic() < deadline:
            text = self._port.readline().decode("utf-8", "replace").strip()
            if text.startswith("[boot]") and "ready" in text:
                return

    def request(self, line: str, timeout: float = 3.0) -> str:
        self._port.reset_input_buffer()
        self._port.write(line.encode("utf-8") + b"\n")
        self._port.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self._port.readline().decode("utf-8", "replace").strip()
            if is_protocol_reply(text):
                return text
        raise TimeoutError("the board did not answer on the USB port")

    def close(self) -> None:
        try:
            self._port.close()
        except OSError:
            pass


def serial_available() -> bool:
    try:
        import serial  # noqa: F401
    except ImportError:
        return False
    return True


def open_serial(path: str, baud: int = 115200):
    """Open ``path`` with DTR/RTS low from the start (see ``SerialChannel``)."""
    import serial
    port = serial.Serial()
    port.port, port.baudrate, port.timeout, port.write_timeout = path, baud, 0.5, 2.0
    port.dtr = False
    port.rts = False
    port.open()
    return port


def list_serial_ports() -> list[str]:
    """USB serial devices that look like a board (macOS ``cu.usb*``, Linux ``ttyACM*`` / ``ttyUSB*``)."""
    patterns = ("/dev/cu.usbmodem*", "/dev/cu.usbserial*", "/dev/ttyACM*", "/dev/ttyUSB*")
    return sorted(p for pat in patterns for p in glob.glob(pat))
