"""The connection wizard of the web page: the ``ConnectPresenter`` actions plus the shared-network steps.

Everything here runs on the engine thread; blocking work goes through ``UiQueue`` helper threads.
The page draws ``ConnectionWizard.state()``. A Wi-Fi password lives only in memory, between the
board joining a network and this computer following it.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..board.channel import Channel, SessionChannel, TcpChannel
from ..board.discovery import (
    AP_HOST,
    AP_PASSWORD,
    AP_SSID,
    BoardInfo,
    TransportFactory,
    _tcp_factory,
    discover,
    probe_board,
    save_last_known,
)
from ..board.host_wifi import HostWifi, default_host_wifi
from ..board.protocol import BoardError, ScanNetwork, parse_wifi_status, validate_credentials
from ..board.provisioner import BoardProvisioner
from ..board.session import BoardSession, LinkState
from ..gui.connect_presenter import ConnectPresenter, network_choice
from ..gui.connection import UiQueue

WAYS = ("direct", "shared")
RETRY_S = 1.0               # between connection attempts (DHCP lag, a stale client on the board)
CONNECT_WINDOW_S = 15.0
FOLLOW_WINDOW_S = 30.0      # after this computer changed network
MANUAL_WINDOW_S = 90.0      # while the user picks the network in the Wi-Fi menu
SWITCH_TRIES = 3
MAX_HOST_CHARS = 253
SETTINGS_URL = "x-apple.systempreferences:com.apple.wifi-settings-extension"


def discover_boards(port: int, last_known: str | None, cancel: threading.Event, skip: list[str]) -> list[BoardInfo]:
    """The usual discovery plus the board's own hotspot address."""
    boards = discover(port, last_known, cancel, skip)
    if AP_HOST not in skip and all(b.host != AP_HOST for b in boards):
        try:
            boards.insert(0, probe_board(AP_HOST, port))
        except (ConnectionError, OSError):
            pass
    return boards


def open_wifi_settings() -> None:
    """Show the macOS Wi-Fi settings (changes nothing by itself)."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", SETTINGS_URL])


@dataclass(frozen=True)
class BoardAccess:
    """Every way the wizard touches the network or this computer; tests replace all of them."""
    host_wifi: HostWifi
    transport_factory: TransportFactory = _tcp_factory
    open_channel: Callable[[str, int], Channel] = TcpChannel
    discover: Callable[..., list[BoardInfo]] = discover_boards
    open_settings: Callable[[], None] = open_wifi_settings
    store: Path | None = None

    @classmethod
    def real(cls) -> "BoardAccess":
        """The computer's own network."""
        return cls(default_host_wifi())


class WebConnectView:
    """``ConnectView`` that keeps what the page shows; ``changed`` marks unsent news."""

    def __init__(self) -> None:
        self.status, self.level, self.busy = "", "off", False
        self.joining = False                        # the board is joining a network
        self.boards: list[BoardInfo] = []
        self.networks: list[ScanNetwork] = []
        self.scanned = False
        self.scan_state = ""                        # "", "running" or "failed": the latest scan
        self.changed = True

    def show_status(self, text: str, level: str) -> None:
        """Set the wizard's status line."""
        self.status, self.level, self.changed = text[:1].upper() + text[1:], level, True

    def set_busy(self, busy: bool) -> None:
        """A background action started or ended."""
        self.busy, self.changed = busy, True
        if not busy:
            self.joining = False
            if self.scan_state == "running":        # no list arrived: an error or Cancel
                self.scan_state = "failed"

    def show_boards(self, boards: list[BoardInfo]) -> None:
        """Replace the list of detected boards."""
        self.boards, self.changed = list(boards), True

    def show_networks(self, networks: list[ScanNetwork]) -> None:
        """Replace the list of networks the board sees."""
        self.networks, self.scanned, self.changed = list(networks), True, True
        self.scan_state = ""

    def show_hotspot_card(self) -> None:
        """The board is back on its hotspot only."""
        self.changed = True


class ConnectionWizard(ConnectPresenter):
    """Way 1 (direct to the board) and way 2 (both on a shared Wi-Fi), one user action at a time."""

    unreachable_hint = "Could not reach the board. Join its own Wi-Fi or connect to it first, then scan again."
    empty_scan_hint = "The board sees no 2.4 GHz networks. Move it closer and scan again."
    no_board_hint = (f"No board on this network yet. A freshly powered board is only on its own Wi-Fi: "
                     f"join the board's Wi-Fi {AP_SSID}.")
    no_board_level = "off"                      # expected right after power-up, not a failure

    def __init__(self, session: BoardSession, access: BoardAccess, port: int,
                 on_ssid: Callable[[str], None] = lambda ssid: None, now: Callable[[], float] = time.monotonic):
        self.access = access
        self.mailbox = UiQueue()
        provisioner = BoardProvisioner(lambda hint: access.discover(port, hint, self.cancel_event, [AP_HOST]))
        super().__init__(session, provisioner, access.host_wifi, self.mailbox, WebConnectView(), port,
                         store=access.store, list_ports=list)        # the web page never opens USB
        self._discover = access.discover
        self.way: str | None = None
        self.joined: tuple[str, str] | None = None      # (network, the board's address on it)
        self.manual = ""                                # network to pick by hand after a failed switch
        self.previous = ""                              # this computer's network before the board's Wi-Fi
        self._password = ""
        self._last_host = ""                            # where the board was last connected
        self._now, self._on_ssid = now, on_ssid
        self._target, self._deadline, self._retry_at = "", 0.0, 0.0
        session.add_listener(self._link_changed)

    # ------------------------------------------------------------ channels (no USB)
    def _channel(self, via_usb: bool) -> Channel:
        if self.session.connected:
            return SessionChannel(self.session)
        if self._last_host not in ("", AP_HOST):        # on a shared network the hotspot is out of reach
            try:
                return self.access.open_channel(self._last_host, self.port)
            except OSError:
                pass
        return self.access.open_channel(AP_HOST, self.port)

    def _reopen_hotspot(self) -> Channel:
        return self.access.open_channel(AP_HOST, self.port)

    # ------------------------------------------------------------ commands from the page
    def command(self, op: str, body: dict) -> None:
        """Apply one ``/api/board`` action; ``ValueError`` explains a rejected one."""
        actions = {
            "way": lambda: self.choose_way(body.get("way")),
            "find": self.find,
            "connect": lambda: self.connect(str(body["host"])),
            "disconnect": self.disconnect,
            "cancel": self.cancel,
            "scan": self.scan,
            "join": lambda: self.board_join(str(body["ssid"]), str(body.get("password", ""))),
            "move_computer": lambda: self._confirmed(body, self.move_computer),
            "join_hotspot": lambda: self._confirmed(body, self.join_board_hotspot),
            "leave": lambda: self.start_hotspot(False),
            "open_settings": self.access.open_settings,
        }
        if op not in actions:
            raise ValueError(f"unknown board command {op!r}")
        actions[op]()

    @staticmethod
    def _confirmed(body: dict, action: Callable[[], None]) -> None:
        if body.get("confirm") is not True:
            raise ValueError("switching this computer's Wi-Fi needs a confirmation")
        action()

    def choose_way(self, way: object) -> None:
        """Remember which of the two ways the page shows."""
        if way not in WAYS:
            raise ValueError(f"unknown way {way!r}")
        self.way = str(way)
        self.view.changed = True

    # ------------------------------------------------------------ connecting
    def connect(self, host: str, window_s: float = CONNECT_WINDOW_S) -> None:
        """Connect to ``host``, trying again until ``window_s`` has passed."""
        host = host.strip()
        if not host or len(host) > MAX_HOST_CHARS or any(c.isspace() for c in host):
            raise ValueError("enter the board's address, for example 192.168.4.1")
        if self.session.connected and host != self.session.host:
            self.session.disconnect()
        self._target, self._deadline, self._retry_at = host, self._now() + window_s, 0.0
        self.view.show_status(f"Connecting to {host}…", "busy")
        self.session.connect(host, self.port)

    def disconnect(self) -> None:
        self._target = ""
        self.session.disconnect()
        self.view.show_status("Disconnected.", "off")

    def cancel(self) -> None:
        """Stop the running action and any further connection attempts."""
        if self._target and not self.session.connected:
            self._target = ""
            self.session.disconnect()
            self.view.show_status("Cancelled.", "off")
        super().cancel()

    def tick(self) -> None:
        """Deliver finished background work and start a due connection attempt."""
        self.mailbox.poll()
        if self._retry_at and self._now() >= self._retry_at:
            self._retry_at = 0.0
            if self._target:
                self.session.connect(self._target, self.port)

    def _link_changed(self) -> None:
        self.view.changed = True
        state = self.session.state
        if state is LinkState.CONNECTED:
            self._reached()
        elif state is LinkState.DISCONNECTED and self.session.error and self._target == self.session.host:
            if self._now() < self._deadline:
                self._retry_at = self._now() + RETRY_S
            else:
                self._target = ""
                self.view.show_status(self._unreachable(self.session.host), "error")
        elif state is LinkState.LOST:
            self.view.show_status("The connection to the board was lost.", "error")

    def _unreachable(self, host: str) -> str:
        if self.joined is not None and host == self.joined[1]:
            return (f"The board joined {self.joined[0]} but this computer cannot reach it at {host}. Is this computer "
                    "on that network? Guest networks and login pages block devices: use Direct to board or a phone "
                    "hotspot.")
        why = self.session.error
        if "route to host" in why.lower():
            why += ". Allow Local Network access for your terminal in System Settings, Privacy & Security; check VPN"
        return f"No answer from {host}: {why}"

    def _reached(self) -> None:
        host = self.session.host
        self._target = self.manual = ""
        self._last_host = host
        save_last_known(host, self.store)
        self.view.show_status("Connected to the board.", "ok")
        if host == AP_HOST:
            self._on_ssid("")
        elif self.joined is not None and host == self.joined[1]:
            self._password = ""
            self._on_ssid(self.joined[0])
        else:
            self._ask_ssid()

    def _ask_ssid(self) -> None:
        self._on_ssid("")

        def learned(future) -> None:
            try:
                ssid = parse_wifi_status(future.result()).ssid
            except (OSError, ValueError, BoardError):
                return                      # older firmware: the network stays unnamed
            self.mailbox.post(lambda: self._set_ssid(ssid))
        self.session.submit(lambda transport: transport.request("WIFI?")).add_done_callback(learned)

    def _set_ssid(self, ssid: str) -> None:
        self._on_ssid(ssid)
        self.view.changed = True

    # ------------------------------------------------------------ way 2
    def scan(self, via_usb: bool | None = None) -> None:
        """Ask the board for its networks again; this also starts the shared way over."""
        if self.busy:
            return
        self.joined, self._password = None, ""
        super().scan(False)
        self.view.scan_state = "running"

    def board_join(self, ssid: str, password: str) -> None:
        """Ask the board to join ``ssid``; this computer does not move yet."""
        try:
            validate_credentials(ssid, password)
        except BoardError as exc:
            self.view.show_status(str(exc), "error")
            return
        if any(n.ssid == ssid and n.is_enterprise for n in self.view.networks):
            self.view.show_status(network_choice(next(n for n in self.view.networks if n.ssid == ssid)).note, "error")
            return
        if self.busy:
            return
        self.cancel_event.clear()
        self.joined, self._password = None, ""
        self.view.show_status(f"Asking the board to join {ssid}…", "busy")
        self.view.joining = True

        def work() -> str:
            channel = self._channel(False)
            try:
                return self.provisioner.board_join(channel, ssid, password, self._progress, self._reopen_hotspot)
            finally:
                channel.close()

        def done(ip: str) -> None:
            self.joined, self._password = (ssid, ip), password
            self.view.show_status(f"The board joined {ssid} at {ip}. Now move this computer to it.", "ok")
        self._run(work, done)

    def move_computer(self) -> None:
        """Switch this computer to the network the board joined, then connect to the board there."""
        if self.joined is None:
            raise ValueError("the board has not joined a network yet")
        if self.busy:
            return
        (ssid, ip), password = self.joined, self._password
        self.session.disconnect()                   # this link dies with the switch; not a failure
        self._switch(ssid, password, ip)

    def join_board_hotspot(self) -> None:
        """Switch this computer to the board's own Wi-Fi (way 1), then connect."""
        if self.busy:
            return
        self.session.disconnect()
        self._switch(AP_SSID, AP_PASSWORD, AP_HOST)

    def _switch(self, ssid: str, password: str, host: str) -> None:
        self.cancel_event.clear()
        self.manual = ""
        self.view.show_status(f"Moving this computer to {ssid}…", "busy")

        def work() -> tuple[str, bool]:
            before = self.host_wifi.current_ssid() or ""
            for _ in range(SWITCH_TRIES):
                if self.cancel_event.is_set():
                    break
                try:
                    self.host_wifi.join(ssid, password)
                    return before, True
                except (RuntimeError, OSError):
                    self.cancel_event.wait(RETRY_S)
            return before, False

        def done(result: tuple[str, bool]) -> None:
            before, switched = result
            if before and before != AP_SSID:
                self.previous = before
            self.connect(host, FOLLOW_WINDOW_S if switched else MANUAL_WINDOW_S)
            if not switched:
                self.manual = ssid
                self.view.show_status(f"This computer could not switch by itself. Pick {ssid} in the Wi-Fi menu; "
                                      "the board is connected as soon as you do.", "error")
        self._run(work, done)

    def start_hotspot(self, via_usb: bool) -> None:
        """Make the board leave the shared network; its own Wi-Fi stays on."""
        if self.busy:
            return
        self.cancel_event.clear()

        def work() -> str:
            channel = self._channel(False)
            try:
                return self.provisioner.start_hotspot(channel)
            finally:
                channel.close()

        def done(_host: str) -> None:
            self.joined, self._password, self.way = None, "", "direct"
            if self.session.host != AP_HOST:
                self.session.disconnect()
            self.view.show_status(f"The board left the network. It is on its own Wi-Fi {AP_SSID}.", "ok")
        self._run(work, done)

    # ------------------------------------------------------------ for the page
    def state(self) -> dict:
        """Everything the wizard shows (never a network password the user typed)."""
        view = self.view
        view.changed = False
        session = self.session
        return {
            "status": view.status, "level": view.level, "busy": view.busy or bool(self._target),
            "state": session.state.value, "joining": view.joining, "host": session.host if session.connected else "",
            "way": self.way, "scanned": view.scanned, "scan": view.scan_state,
            "manual": self.manual, "previous": self.previous,
            "can_switch": self.can_switch_computer_wifi(),
            "hotspot": {"ssid": AP_SSID, "password": AP_PASSWORD, "host": AP_HOST},
            "boards": [{"host": b.host, "device": b.device, "rtt": round(b.rtt_ms, 1)} for b in view.boards],
            "networks": [self._network(n) for n in view.networks],
            "joined": None if self.joined is None else {"ssid": self.joined[0], "ip": self.joined[1]},
        }

    @staticmethod
    def _network(net: ScanNetwork) -> dict:
        choice = network_choice(net)
        return {"ssid": net.ssid, "bars": net.bars, "open": net.is_open, "joinable": choice.joinable,
                "note": choice.note}
