"""Switching THIS computer's WiFi (macOS only, and only from an explicit, warned button)."""

from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod


class HostWifi(ABC):
    """The computer's own WiFi interface."""

    @abstractmethod
    def current_ssid(self) -> str | None: ...

    @abstractmethod
    def join(self, ssid: str, password: str) -> None:
        """Join a network; raises ``RuntimeError`` with a user-readable message on failure."""


class NullHostWifi(HostWifi):
    """Used where switching is not supported; the GUI hides the button."""

    def current_ssid(self) -> str | None:
        return None

    def join(self, ssid: str, password: str) -> None:
        raise RuntimeError("Switching WiFi from the simulator is only supported on macOS.")


class MacNetworksetup(HostWifi):
    """macOS ``networksetup``. The password is a command-line argument (visible to ``ps``): accepted tradeoff."""

    def __init__(self, run=subprocess.run):
        self._run = run

    def _device(self) -> str:
        out = self._run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=10).stdout
        device, is_wifi = None, False
        for line in out.splitlines():
            if line.startswith("Hardware Port:"):
                is_wifi = line.split(":", 1)[1].strip() in ("Wi-Fi", "AirPort")
            elif line.startswith("Device:") and is_wifi:
                device = line.split(":", 1)[1].strip()
                break
        if device is None:
            raise RuntimeError("No WiFi interface found on this computer.")
        return device

    def current_ssid(self) -> str | None:
        out = self._run(["networksetup", "-getairportnetwork", self._device()],
                        capture_output=True, text=True, timeout=10).stdout
        return out.split(":", 1)[1].strip() if out.startswith("Current Wi-Fi Network:") else None

    def join(self, ssid: str, password: str) -> None:
        device = self._device()
        try:
            result = self._run(["networksetup", "-setairportnetwork", device, ssid, password],
                               capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:    # its text holds the whole command line, password included
            raise RuntimeError("Joining that WiFi took too long. Join it from the WiFi menu instead.") from None
        text = (result.stdout + result.stderr).strip()
        if result.returncode != 0 or "Failed" in text or "Could not" in text:
            raise RuntimeError("This computer could not join that WiFi. Join it from the WiFi menu instead.")


def default_host_wifi() -> HostWifi:
    return MacNetworksetup() if sys.platform == "darwin" else NullHostWifi()
