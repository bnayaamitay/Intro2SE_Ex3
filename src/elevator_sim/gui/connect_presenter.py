"""Logic of the "Connect to ESP32" window (no Tk, so it is testable without a display).

The window (``connect_dialog.ConnectDialog``) is a thin view; every action here runs on a helper
thread (``UiQueue.submit``) and reports back on the Tk thread, so the window never freezes.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from ..board.channel import (
    Channel,
    SerialChannel,
    SessionChannel,
    TcpChannel,
    list_serial_ports,
    open_serial,
    serial_available,
)
from ..board.discovery import AP_HOST, AP_PASSWORD, AP_SSID, BoardInfo, discover, load_last_known
from ..board.host_wifi import HostWifi, NullHostWifi
from ..board.protocol import BoardError, ScanNetwork, validate_credentials
from ..board.provisioner import BoardProvisioner
from ..board.session import BoardSession

SCAN_BUSY_RETRIES = 6        # ERR busy: the board is still finishing something; ask again a few times
SCAN_BUSY_WAIT_S = 1.0

BAND_NOTE = ("The board sees 2.4 GHz networks only. Open campus Wi-Fi with a login page, or networks that isolate "
             "devices, will not work: use a phone hotspot (on iPhone turn on \"Maximize Compatibility\").")


@dataclass(frozen=True)
class NetworkChoice:
    """What the window offers after the user picks a scanned network."""
    needs_password: bool
    joinable: bool
    note: str


def network_choice(net: ScanNetwork | None) -> NetworkChoice:
    """Open networks need no password; enterprise networks cannot be joined (they need a username)."""
    if net is None:
        return NetworkChoice(False, False, "")
    if net.is_enterprise:
        return NetworkChoice(False, False, "Not supported: this network needs a username as well as a password.")
    if net.is_open:
        return NetworkChoice(False, True, "Open network: no password needed.")
    return NetworkChoice(True, True, "")


def signal_text(net: ScanNetwork) -> str:
    """Signal bars as text, e.g. ``▂▄▆·`` for 3 of 4."""
    return "".join(c if i < net.bars else "·" for i, c in enumerate("▂▄▆█"))


def network_label(net: ScanNetwork) -> str:
    """One list row: signal, lock (secured) and name; enterprise networks say why they are greyed."""
    lock = "  " if net.is_open else "🔒"
    suffix = "   (not supported: needs username)" if net.is_enterprise else ""
    return f"{signal_text(net)}  {lock} {net.ssid}{suffix}"


class ConnectView(Protocol):
    """What the presenter needs from the window; all calls happen on the Tk thread."""

    def show_status(self, text: str, level: str) -> None: ...       # level: ok, busy, error, off

    def set_busy(self, busy: bool) -> None: ...

    def show_boards(self, boards: list[BoardInfo]) -> None: ...

    def show_hotspot_card(self) -> None: ...

    def show_networks(self, networks: list[ScanNetwork]) -> None: ...


class ConnectPresenter:
    """Find boards, connect, give the board a WiFi network, or ask it to open its own hotspot."""

    def __init__(self, session: BoardSession, provisioner: BoardProvisioner, host_wifi: HostWifi, ui,
                 view: ConnectView, port: int, store: Path | None = None,
                 list_ports: Callable[[], list[str]] = list_serial_ports,
                 open_port: Callable[[str], object] = open_serial):
        self.session, self.provisioner, self.host_wifi, self.ui, self.view = session, provisioner, host_wifi, ui, view
        self.port, self.store = port, store
        self._list_ports, self._open_port = list_ports, open_port
        self.cancel_event = threading.Event()
        self._usb: tuple[str, SerialChannel] | None = None   # one USB link per window: opening it reboots the board
        self.busy = False
        self._generation = 0                         # bumped by every action and by cancel: stale results are dropped

    # ------------------------------------------------------------ helpers
    def usb_ports(self) -> list[str]:
        return self._list_ports()

    def usb_ready(self) -> bool:
        """A board is plugged in and the optional ``pyserial`` package is installed."""
        return serial_available() and bool(self._list_ports())

    def scan_available(self) -> bool:
        """A channel that surely reaches the board exists (USB cable or the live link): safe to scan on its own."""
        return self.usb_ready() or self.session.connected

    def can_switch_computer_wifi(self) -> bool:
        return not isinstance(self.host_wifi, NullHostWifi)

    def cancel(self) -> None:
        """Stop waiting for the running Find / join: the window is usable again, a late result is ignored."""
        if not self.busy:
            return
        self.cancel_event.set()
        self._generation += 1
        self.busy = False
        self.view.set_busy(False)
        self.view.show_status("Cancelled.", "off")

    def close(self) -> None:
        """The window was closed: stop scans, drop their late results and release the USB port."""
        self.cancel_event.set()
        if self._usb is not None:
            self._usb[1].close()
            self._usb = None

    def _channel(self, via_usb: bool) -> Channel:
        if via_usb:
            ports = self._list_ports()
            if not ports:
                raise ConnectionError("No USB board found. Plug the board in with a data cable.")
            return self._usb_channel(ports[0])
        if self.session.connected:
            return SessionChannel(self.session)      # never a second client while the link is up
        return TcpChannel(AP_HOST, self.port)

    def _usb_channel(self, path: str) -> SerialChannel:
        """The window's one USB link (the board reboots when it opens, so it is opened once and reused)."""
        if self._usb is not None and self._usb[0] != path:
            self._usb[1].close()
            self._usb = None
        if self._usb is None:
            self._usb = (path, SerialChannel(lambda: self._open_port(path)))
        return self._usb[1]

    def _release(self, channel: Channel) -> None:
        """Close a per-action channel; the shared USB link stays open until the window closes."""
        if self._usb is None or channel is not self._usb[1]:
            channel.close()

    def _scan_with_retry(self, channel: Channel) -> list[ScanNetwork]:
        for attempt in range(SCAN_BUSY_RETRIES + 1):
            try:
                return self.provisioner.scan_networks(channel)
            except BoardError as exc:
                if exc.code != "busy" or attempt == SCAN_BUSY_RETRIES or self.cancel_event.is_set():
                    raise
                self._progress("The board is busy, retrying…")
                self.cancel_event.wait(SCAN_BUSY_WAIT_S)
        raise AssertionError("unreachable")

    def _reopen_hotspot(self) -> Channel:
        """A fresh link to the board's own hotspot, used to read why a join over TCP did not succeed."""
        return TcpChannel(AP_HOST, self.port)

    def _run(self, work: Callable[[], object], done: Callable[[object], None]) -> None:
        if self.busy:
            return
        self.busy = True
        self._generation += 1
        generation = self._generation
        self.view.set_busy(True)

        def finished(result, exc) -> None:
            if generation != self._generation:       # cancelled meanwhile
                return
            self.busy = False
            if self.cancel_event.is_set():
                return
            self.view.set_busy(False)
            if exc is not None:
                self.view.show_status(self._message(exc), "error")
            else:
                done(result)
        self.ui.submit(work, finished)

    @staticmethod
    def _message(exc: BaseException) -> str:
        if isinstance(exc, TimeoutError) and not str(exc):
            return "The board did not answer."
        return str(exc) or exc.__class__.__name__

    def _progress(self, text: str) -> None:
        self.ui.post(lambda: None if self.cancel_event.is_set() else self.view.show_status(text, "busy"))

    # ------------------------------------------------------------ actions
    def find(self) -> None:
        """Look for boards (last address, ``smartelevator.local`` and a scan). Never opens a second link."""
        if self.busy:
            return
        self.view.show_status("Looking for boards on this network…", "busy")
        self.cancel_event.clear()
        connected = self.session.info if self.session.connected else None
        skip = [connected.host] if connected else []

        def work() -> list[BoardInfo]:
            found = discover(self.port, load_last_known(self.store), self.cancel_event, skip)
            return ([connected] if connected else []) + found

        def done(boards) -> None:
            self.view.show_boards(boards)
            if boards:
                self.view.show_status(f"Found {len(boards)} board(s).", "ok")
            else:
                self.view.show_status("No board found on this network. Is it powered and on the same WiFi? "
                                      "You can also use the board's own hotspot or USB.", "error")
        self._run(work, done)

    def scan(self, via_usb: bool | None = None) -> None:
        """Ask the BOARD which networks it sees (not this computer). Takes a few seconds; never on the Tk thread."""
        if self.busy:
            return
        if via_usb is None:
            via_usb = self.usb_ready()
        reachable = via_usb or self.session.connected
        self.cancel_event.clear()
        self.view.show_status("The board is scanning for Wi-Fi networks…", "busy")

        def work() -> list[ScanNetwork]:
            channel = self._channel(via_usb)
            try:
                return self._scan_with_retry(channel)
            except (ConnectionError, TimeoutError, OSError) as exc:
                if reachable:
                    raise
                raise ConnectionError("Could not reach the board. Plug it in with USB, join its own hotspot "
                                      "(Board hotspot tab) or connect to it first, then press Scan.") from exc
            finally:
                self._release(channel)

        def done(networks) -> None:
            self.view.show_networks(networks)
            if networks:
                self.view.show_status(f"The board sees {len(networks)} network(s). Pick yours.", "ok")
            else:
                self.view.show_status("The board sees no 2.4 GHz networks. Move it closer, or type the name "
                                      "under Other network.", "error")
        self._run(work, done)

    def connect(self, host: str) -> None:
        host = host.strip()
        if not host:
            self.view.show_status("Enter the board's address first, or press Find boards.", "error")
            return
        self.session.connect(host, self.port)

    def disconnect(self) -> None:
        self.session.disconnect()

    def join_wifi(self, ssid: str, password: str, via_usb: bool) -> None:
        """Make the board join ``ssid``; on success connect to it at its new address."""
        try:
            validate_credentials(ssid, password)
        except BoardError as exc:
            self.view.show_status(str(exc), "error")
            return
        self.cancel_event.clear()

        def work() -> BoardInfo:
            channel = self._channel(via_usb)
            try:
                return self.provisioner.join_network(channel, ssid, password, self._progress,
                                                     reopen=self._reopen_hotspot if not via_usb else None)
            finally:
                self._release(channel)

        def done(info) -> None:
            self.view.show_status(f"The board joined {ssid} at {info.host}. Connecting…", "ok")
            self.session.connect(info.host, info.port)
        self._run(work, done)

    def start_hotspot(self, via_usb: bool) -> None:
        """Ask the board to broadcast its own WiFi."""
        self.cancel_event.clear()

        def work() -> str:
            channel = self._channel(via_usb)
            try:
                return self.provisioner.start_hotspot(channel)
            finally:
                self._release(channel)

        def done(_host) -> None:
            self.view.show_hotspot_card()
            self.view.show_status(f"The board now broadcasts {AP_SSID}. Join it, then press Connect.", "ok")
        self._run(work, done)

    def join_board_hotspot(self) -> None:
        """macOS only: switch THIS computer to the board's hotspot (the view asks for confirmation first)."""
        self.cancel_event.clear()
        self._run(lambda: self.host_wifi.join(AP_SSID, AP_PASSWORD), lambda _r: self._hotspot_joined())

    def _hotspot_joined(self) -> None:
        self.view.show_status(f"This computer joined {AP_SSID}. Connecting…", "ok")
        self.session.connect(AP_HOST, self.port)

    def forget_network(self, via_usb: bool) -> None:
        """Erase the WiFi saved on the board."""
        self.cancel_event.clear()

        def work() -> None:
            channel = self._channel(via_usb)
            try:
                self.provisioner.forget_network(channel)
            finally:
                self._release(channel)
        self._run(work, lambda _r: self.view.show_status("The board forgot its saved WiFi.", "ok"))
