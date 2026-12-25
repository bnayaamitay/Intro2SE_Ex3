"""Pure helpers for the board's ``WIFI*`` text commands (no I/O); see docs/06_protocol_and_esp32.md."""

from __future__ import annotations

import json
from dataclasses import dataclass

SSID_MAX_BYTES = 32
PASS_MIN_BYTES, PASS_MAX_BYTES = 8, 63

SCAN_TIMEOUT_S = 12.0        # the board scans for 2-4 s (8 s at most) before it answers
AUTH_NAMES = ("open", "wpa", "wpa2", "wpa3", "wpa2-wpa3", "enterprise", "other")

ERROR_TEXT = {
    "scan-failed": "the board could not scan for networks; try again",
    "busy": "the board is in use by another computer",
    "bad-cmd": "the board did not understand the command (old firmware?)",
    "bad-json": "the board could not read the request",
    "bad-ssid": "the network name must be 1 to 32 bytes",
    "bad-pass": "the password must be empty (open network) or 8 to 63 bytes",
    "join-failed": "wrong password or the network is out of range; the board is still on its own hotspot",
    "subnet-clash": "that network uses the same addresses as the board's hotspot (192.168.4.x); "
                    "use the direct connection instead",
    "line-too-long": "the request was too long for the board",
}


class BoardError(Exception):
    """The board answered ``ERR <code> [detail]`` (or a join failed); ``str()`` is user friendly."""

    def __init__(self, code: str, detail: str = ""):
        self.code, self.detail = code, detail
        text = ERROR_TEXT.get(code, f"the board reported an error ({code})")
        super().__init__(f"{text} ({detail})" if detail else text)


@dataclass(frozen=True)
class WifiStatus:
    """The board's answer to ``WIFI?``."""
    mode: str          # "sta" or "ap"
    state: str         # "idle", "joining" or "failed"
    ssid: str
    ip: str
    rssi: int
    saved: bool
    host: str

    @property
    def joined(self) -> bool:
        return self.mode == "sta" and self.state == "idle" and bool(self.ip)


@dataclass(frozen=True)
class ScanNetwork:
    """One network the board sees (an entry of ``WIFI SCAN``)."""
    ssid: str
    rssi: int
    channel: int
    auth: str                      # one of AUTH_NAMES

    @property
    def is_open(self) -> bool:
        return self.auth == "open"

    @property
    def is_enterprise(self) -> bool:
        """WPA-Enterprise needs a username as well; the board cannot join it."""
        return self.auth == "enterprise"

    @property
    def bars(self) -> int:
        """Signal strength as 1 to 4 bars (like the macOS menu)."""
        return 4 if self.rssi >= -55 else 3 if self.rssi >= -65 else 2 if self.rssi >= -75 else 1


def validate_credentials(ssid: str, password: str) -> None:
    """Same limits as the firmware (bytes, not characters); raises ``BoardError``."""
    if not 1 <= len(ssid.encode("utf-8")) <= SSID_MAX_BYTES:
        raise BoardError("bad-ssid")
    n = len(password.encode("utf-8"))
    if n != 0 and not PASS_MIN_BYTES <= n <= PASS_MAX_BYTES:
        raise BoardError("bad-pass")


def cmd_wifi_query() -> str:
    return "WIFI?"


def cmd_wifi_set(ssid: str, password: str) -> str:
    validate_credentials(ssid, password)
    return "WIFI SET " + json.dumps({"ssid": ssid, "pass": password}, separators=(",", ":"))


def cmd_wifi_ap() -> str:
    return "WIFI AP"


def cmd_wifi_scan() -> str:
    return "WIFI SCAN"


def parse_error(line: str) -> BoardError | None:
    """``ERR busy`` -> ``BoardError('busy')``; any other line -> ``None``."""
    if not line.startswith("ERR"):
        return None
    parts = line[3:].strip().split(None, 1)
    return BoardError(parts[0] if parts else "unknown", parts[1] if len(parts) > 1 else "")


def parse_wifi_status(line: str) -> WifiStatus:
    """Parse ``WIFI {...}``; raises ``BoardError`` for ``ERR ...`` and ``ValueError`` for anything else."""
    err = parse_error(line)
    if err is not None:
        raise err
    if not line.startswith("WIFI "):
        raise ValueError(f"not a WIFI status line: {line[:40]!r}")
    try:
        d = json.loads(line[5:])
        return WifiStatus(d["mode"], d["state"], d.get("ssid", ""), d.get("ip", ""), int(d.get("rssi", 0)),
                          bool(d.get("saved", False)), d.get("host", ""))
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError(f"bad WIFI status line: {exc}") from exc


def parse_wifi_scan(line: str) -> list[ScanNetwork]:
    """Parse ``WIFI SCAN [...]`` (strongest first, as sent); raises ``BoardError`` for ``ERR ...``.

    Entries that are malformed are skipped; a line that is not a scan reply raises ``ValueError``.
    """
    err = parse_error(line)
    if err is not None:
        raise err
    if not line.startswith("WIFI SCAN "):
        raise ValueError(f"not a WIFI SCAN line: {line[:40]!r}")
    try:
        items = json.loads(line[len("WIFI SCAN "):])
    except json.JSONDecodeError as exc:
        raise ValueError(f"bad WIFI SCAN line: {exc}") from exc
    if not isinstance(items, list):
        raise ValueError("bad WIFI SCAN line: not a list")
    nets = []
    for item in items:
        try:
            auth = item.get("auth", "other")
            nets.append(ScanNetwork(str(item["ssid"]), int(item["rssi"]), int(item.get("ch", 0)),
                                    auth if auth in AUTH_NAMES else "other"))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return [n for n in nets if n.ssid]
