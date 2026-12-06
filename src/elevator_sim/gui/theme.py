"""Colours, fonts and small colour helpers shared by the GUI widgets."""

from __future__ import annotations

import math

CAR_COLORS = ["#2f80ed", "#f2994a", "#27ae60", "#9b51e0", "#eb5757", "#00a8a8", "#c9a227", "#6b7c8f",
              "#d6336c", "#4c9a2a", "#7048e8", "#1c7ed6", "#e8590c", "#0ca678", "#f59f00", "#495057"]

UI_BG = "#151a21"          # window / panels
UI_PANEL = "#1d242d"
UI_CARD = "#232c37"
UI_BORDER = "#313c4a"
UI_TEXT = "#e6edf3"
UI_MUTED = "#8b98a8"
UI_ACCENT = "#4dabf7"
UI_GOOD = "#51cf66"
UI_WARN = "#fcc419"
UI_BAD = "#ff6b6b"

LED_ON = "#ffb000"         # amber 7-segment style indicators
LED_OFF = "#3a2a00"
LANTERN_UP = "#3ddc84"
LANTERN_DOWN = "#ff5c5c"

SKIN = ["#f1c27d", "#e0ac69", "#c68642", "#8d5524", "#ffdbac", "#d4a373"]
HAIR = ["#2b1b0e", "#4a2c16", "#151515", "#7a4b23", "#b5651d", "#3d3d3d", "#d9b26f"]
SHIRTS = ["#e63946", "#457b9d", "#2a9d8f", "#e9c46a", "#f4a261", "#6d597a", "#264653", "#b5179e",
          "#4361ee", "#8ac926", "#ff924c", "#1982c4", "#6a4c93", "#c1121f", "#588157", "#fb8500"]
PANTS = ["#1d3557", "#2f3e46", "#22223b", "#3d405b", "#283618", "#4a4e69"]

FONT = "Helvetica"
MONO = "Menlo"


def car_color(i: int | None) -> str:
    return "#9aa5b1" if i is None else CAR_COLORS[i % len(CAR_COLORS)]


def hex_to_rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def rgb_to_hex(r: float, g: float, b: float) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in (r, g, b))


def mix(a: str, b: str, t: float) -> str:
    """Linear blend of two colours (t=0 -> a, t=1 -> b)."""
    t = max(0.0, min(1.0, t))
    ra, ga, ba = hex_to_rgb(a)
    rb, gb, bb = hex_to_rgb(b)
    return rgb_to_hex(ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t)


def shade(c: str, f: float) -> str:
    """f < 0 darkens, f > 0 lightens."""
    return mix(c, "#000000", -f) if f < 0 else mix(c, "#ffffff", f)


# --------------------------------------------------------------------- daylight
# (hour, sky top, sky horizon) - interpolated for the current time of day.
_SKY = [
    (0.0, "#070b1a", "#1a2240"),
    (5.0, "#0d1530", "#3a3150"),
    (6.2, "#3b4a7a", "#f2a65a"),
    (7.5, "#6fa8dc", "#ffd59e"),
    (9.0, "#5aa9e6", "#bfe3f7"),
    (16.0, "#4f9fe0", "#cbe8f8"),
    (18.2, "#4a6fa5", "#ffb26b"),
    (19.4, "#2b3566", "#e0735a"),
    (20.6, "#0e1533", "#2c2850"),
    (24.0, "#070b1a", "#1a2240"),
]


def sky_colors(hour: float) -> tuple[str, str]:
    hour %= 24.0
    for (h0, t0, b0), (h1, t1, b1) in zip(_SKY, _SKY[1:]):
        if h0 <= hour <= h1:
            f = (hour - h0) / (h1 - h0) if h1 > h0 else 0.0
            return mix(t0, t1, f), mix(b0, b1, f)
    return _SKY[0][1], _SKY[0][2]


def daylight(hour: float) -> float:
    """0 at night, 1 at noon - smooth."""
    hour %= 24.0
    if not 6.0 <= hour <= 19.0:
        return 0.0
    return math.sin(math.pi * (hour - 6.0) / 13.0) ** 0.6


def hashed(*values: int) -> int:
    """Small deterministic hash (stable across runs, unlike ``hash``)."""
    h = 2166136261
    for v in values:
        h = ((h ^ (v & 0xFFFFFFFF)) * 16777619) & 0xFFFFFFFF
    return h
