"""Telling the board which WiFi to use (``WIFI SET`` / ``WIFI AP`` / ``WIFI CLEAR``), over any ``Channel``."""

from __future__ import annotations

import time
from typing import Callable

from .channel import Channel
from .discovery import BoardInfo
from .protocol import (
    SCAN_TIMEOUT_S,
    BoardError,
    ScanNetwork,
    WifiStatus,
    cmd_wifi_ap,
    cmd_wifi_clear,
    cmd_wifi_query,
    cmd_wifi_scan,
    cmd_wifi_set,
    parse_error,
    parse_wifi_scan,
    parse_wifi_status,
)

JOIN_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 1.0
HOTSPOT_RECHECK_S = 12.0     # how long the board gets to reopen its hotspot after a failed join


class BoardProvisioner:
    """Blocking operations; run them on a helper thread. ``discover_fn(ip_hint)`` finds the board afterwards."""

    def __init__(self, discover_fn: Callable[[str | None], list[BoardInfo]],
                 now: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._discover, self._now, self._sleep = discover_fn, now, sleep

    def status(self, channel: Channel) -> WifiStatus:
        return parse_wifi_status(channel.request(cmd_wifi_query()))

    def scan_networks(self, channel: Channel) -> list[ScanNetwork]:
        """The networks the BOARD sees (not this computer), strongest first. Takes 2 to 5 seconds."""
        return parse_wifi_scan(channel.request(cmd_wifi_scan(), SCAN_TIMEOUT_S))

    def join_network(self, channel: Channel, ssid: str, password: str,
                     on_progress: Callable[[str], None] = lambda text: None,
                     reopen: Callable[[], Channel] | None = None) -> BoardInfo:
        """Make the board join ``ssid`` and return it once it answers on the new network.

        ``reopen`` opens a new link to the board's hotspot; it is used when the first link dropped (TCP) and the
        board is not found on the network, to read whether the join failed. Raises ``BoardError('join-failed')``
        (the board fell back to its hotspot) or ``TimeoutError``. Credentials are saved on the board only after a
        successful join.
        """
        command = cmd_wifi_set(ssid, password)       # validates first, nothing is sent for bad input
        on_progress("Sending the network to the board…")
        reply = channel.request(command)
        err = parse_error(reply)
        if err is not None:
            raise err
        if reply != "OK WIFI JOINING":
            raise BoardError("bad-cmd", reply[:40])
        on_progress(f"The board is joining {ssid}…")
        ip_hint = self._wait_for_join(channel)
        on_progress("Joined. Looking for the board on the network…")
        boards = self._discover(ip_hint)
        if boards:
            return boards[0]
        if ip_hint is None:
            self._explain_dropped_join(reopen)
        raise TimeoutError("The board joined the network but this computer cannot reach it. "
                           "Make sure this computer is on the same network, then press Find boards.")

    def _explain_dropped_join(self, reopen: Callable[[], Channel] | None) -> None:
        """The link dropped and nothing answered on the network: ask the board's hotspot what happened.

        Raises ``join-failed`` when the board is back on its hotspot, or a ``TimeoutError`` saying that the
        outcome is unknown. Returns when the board reports that it joined (the caller then says it is unreachable).
        """
        unknown = TimeoutError("The board dropped this connection while joining, and it did not answer on its "
                               "hotspot or on this network, so the result is unknown. Check that the board is "
                               "powered and this computer is on the same network, then press Find boards.")
        if reopen is None:
            raise unknown
        deadline = self._now() + HOTSPOT_RECHECK_S
        while True:
            try:
                link = reopen()
                try:
                    st = self.status(link)
                finally:
                    link.close()
            except (ConnectionError, OSError, TimeoutError, ValueError):
                if self._now() >= deadline:
                    raise unknown from None
                self._sleep(POLL_INTERVAL_S)
                continue
            if st.joined:
                return
            if st.state == "failed" or st.mode == "ap":
                raise BoardError("join-failed")
            if self._now() >= deadline:
                raise unknown
            self._sleep(POLL_INTERVAL_S)

    def _wait_for_join(self, channel: Channel) -> str | None:
        """Poll ``WIFI?``; returns the board's new IP, or ``None`` when the link dropped (TCP on the hotspot)."""
        deadline = self._now() + JOIN_TIMEOUT_S
        while self._now() < deadline:
            self._sleep(POLL_INTERVAL_S)
            try:
                st = self.status(channel)
            except (ConnectionError, OSError, TimeoutError) as exc:
                drops = getattr(channel, "link_drops", None)
                if drops is False or (isinstance(exc, TimeoutError) and drops is not True):
                    raise                            # USB never drops; a silent TCP peer is not proof either
                return None                          # the board left its hotspot: expected over TCP
            if st.state == "failed" or (st.mode == "ap" and st.state == "idle"):
                raise BoardError("join-failed")
            if st.joined:
                return st.ip
        raise TimeoutError("The board did not finish joining the network in time.")

    def start_hotspot(self, channel: Channel) -> str:
        """Switch the board to its own WiFi; returns the address to use (``192.168.4.1``)."""
        reply = channel.request(cmd_wifi_ap())
        err = parse_error(reply)
        if err is not None:
            raise err
        if not reply.startswith("OK WIFI AP"):
            raise BoardError("bad-cmd", reply[:40])
        return reply.split()[-1]

    def forget_network(self, channel: Channel) -> None:
        reply = channel.request(cmd_wifi_clear())
        err = parse_error(reply)
        if err is not None:
            raise err
