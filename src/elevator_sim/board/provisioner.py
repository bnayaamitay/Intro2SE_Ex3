"""Telling the board which WiFi to join or leave (``WIFI SET`` / ``WIFI AP``), over any ``Channel``.

The board's own hotspot is always up, so a dropped link while joining is answered by reopening the hotspot
and asking there; it is never treated as "the board moved", which would find ``192.168.4.1`` and call it joined.
"""

from __future__ import annotations

import ipaddress
import time
from typing import Callable

from .channel import Channel
from .discovery import AP_HOST, BoardInfo
from .protocol import (
    SCAN_TIMEOUT_S,
    BoardError,
    ScanNetwork,
    WifiStatus,
    cmd_wifi_ap,
    cmd_wifi_query,
    cmd_wifi_scan,
    cmd_wifi_set,
    parse_error,
    parse_wifi_scan,
    parse_wifi_status,
)

JOIN_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 1.0
HOTSPOT_NET = ipaddress.ip_network(f"{AP_HOST}/24", strict=False)


def _is_link_drop(channel: Channel, exc: Exception) -> bool:
    """A TCP link may die while the board changes channel; USB never drops and a silent peer is not proof."""
    drops = getattr(channel, "link_drops", None)
    if not isinstance(exc, OSError) or drops is False:
        return False
    return drops is True or not isinstance(exc, TimeoutError)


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

    def board_join(self, channel: Channel, ssid: str, password: str,
                   on_progress: Callable[[str], None] = lambda text: None,
                   reopen: Callable[[], Channel] | None = None) -> str:
        """Make the board join ``ssid`` and return its address on that network (the board stores nothing).

        ``reopen`` opens a new link to the board's hotspot, used when the first link dropped (TCP). Raises
        ``BoardError('join-failed')`` (the board is on its hotspot only), ``BoardError('subnet-clash')`` or
        ``TimeoutError``.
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
        ip = self._wait_for_join(channel, reopen)
        if ipaddress.ip_address(ip) in HOTSPOT_NET:
            raise BoardError("subnet-clash", ip)
        return ip

    def join_network(self, channel: Channel, ssid: str, password: str,
                     on_progress: Callable[[str], None] = lambda text: None,
                     reopen: Callable[[], Channel] | None = None) -> BoardInfo:
        """``board_join``, then find the board at its new address (never at its hotspot address)."""
        ip = self.board_join(channel, ssid, password, on_progress, reopen)
        on_progress("Joined. Looking for the board on the network…")
        board = next((b for b in self._discover(ip) if b.host == ip), None)
        if board is not None:
            return board          # never another board: ``ip`` is not the hotspot address (checked in board_join)
        raise TimeoutError(f"The board joined {ssid} at {ip} but this computer cannot reach it. "
                           "Make sure this computer is on the same network, then press Find boards.")

    def _wait_for_join(self, channel: Channel, reopen: Callable[[], Channel] | None) -> str:
        """Poll ``WIFI?`` until joined or the deadline; after a dropped link, poll through ``reopen``."""
        unknown = TimeoutError("The board dropped this connection while joining and did not answer on its "
                               "hotspot again, so the result is unknown. Join the board's Wi-Fi and try again.")
        deadline = self._now() + JOIN_TIMEOUT_S
        link: Channel | None = channel
        dropped = False
        try:
            while self._now() < deadline:
                self._sleep(POLL_INTERVAL_S)
                try:
                    link = link or reopen()
                    st = self.status(link)
                except (OSError, ValueError, BoardError) as exc:
                    if not dropped:
                        if not _is_link_drop(channel, exc):
                            raise
                        if reopen is None:
                            raise unknown from exc
                        dropped = True
                    elif isinstance(exc, BoardError) and exc.code != "busy":
                        raise
                    if link is not None and link is not channel:
                        link.close()
                    link = None
                    continue
                if st.state == "failed" or (st.mode == "ap" and st.state == "idle"):
                    raise BoardError("join-failed")
                if st.joined:
                    return st.ip
            if link is None:
                raise unknown
            raise TimeoutError("The board did not finish joining the network in time.")
        finally:
            if link is not None and link is not channel:
                link.close()

    def start_hotspot(self, channel: Channel) -> str:
        """Make the board leave the joined network; returns its hotspot address (``192.168.4.1``)."""
        reply = channel.request(cmd_wifi_ap())
        err = parse_error(reply)
        if err is not None:
            raise err
        if not reply.startswith("OK WIFI AP"):
            raise BoardError("bad-cmd", reply[:40])
        return reply.split()[-1]
