"""Destination-dispatch touch terminal (right-hand panel).

The user picks the floor they stand on (◀ ▶ or by clicking a floor in the building),
presses the destination on the round keypad, and the screen answers with the car to
take - like a real destination-control terminal - then tracks the trip live:
countdown to the car, riding, arrived (with the measured wait and journey times).
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Sequence

from ..model import Passenger, PassengerState
from .theme import UI_BG, UI_MUTED, car_color, shade

BEZEL = "#0f1318"
SCREEN = "#0b1a2a"
SCREEN_HI = "#123150"
KEY = "#1b3b5c"
KEY_HOVER = "#2a5a8a"
KEY_TEXT = "#e7f5ff"
KEY_DISABLED = "#18242f"


class Kiosk(tk.Canvas):
    def __init__(self, master, floors: Sequence[int], lobby: int, on_source: Callable[[int], None],
                 on_call: Callable[[int], None], width: int = 420):
        self.floors = list(floors)
        n = len(self.floors)
        self.cols = 5 if n <= 30 else 8
        rows = (n + self.cols - 1) // self.cols
        self.key_r = min(24, int((width - 60) / self.cols / 2.4))
        self.key_pitch = self.key_r * 2.45
        self.keys_top = 118
        height = int(self.keys_top + rows * self.key_pitch + 150)
        super().__init__(master, width=width, height=height, bg=UI_BG, highlightthickness=0)
        self.W, self.H = width, height
        self.lobby = lobby
        self.on_source = on_source
        self.on_call = on_call
        self.source = lobby
        self.reachable: set[int] = set(self.floors)
        self.trip: Passenger | None = None
        self.car_name = ""
        self._hover: int | None = None
        self._key_pos: dict[int, tuple[float, float]] = {}
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hover(None))
        self.bind("<Button-1>", self._click)
        self._draw_frame()
        self._draw_keys()

    # ------------------------------------------------------------ API
    def set_source(self, floor: int, reachable: set[int]) -> None:
        self.source = floor
        self.reachable = reachable
        self._draw_frame()
        self._draw_keys()

    def set_trip(self, p: Passenger | None, car_name: str = "") -> None:
        self.trip = p
        self.car_name = car_name

    def update_live(self, now: float) -> None:
        """Redraw the answer area (called every frame)."""
        self.delete("live")
        t = "live"
        y0 = self.keys_top + ((len(self.floors) + self.cols - 1) // self.cols) * self.key_pitch + 6
        x0, x1 = 24, self.W - 24
        self.create_rectangle(x0, y0, x1, self.H - 22, fill=SCREEN_HI, outline="", tags=t)
        p = self.trip
        if p is None:
            self.create_text((x0 + x1) / 2, y0 + 40, text="Press your destination", fill=KEY_TEXT,
                             font=("Helvetica", 15, "bold"), tags=t)
            self.create_text((x0 + x1) / 2, y0 + 70, text="The system tells you which elevator to take",
                             fill=UI_MUTED, font=("Helvetica", 10), tags=t)
            return
        col = car_color(p.car_id)
        # big car badge
        bx, by, r = x0 + 50, y0 + 58, 36
        self.create_oval(bx - r - 4, by - r - 4, bx + r + 4, by + r + 4, fill=shade(col, -0.5), outline="", tags=t)
        self.create_oval(bx - r, by - r, bx + r, by + r, fill=col, outline="#ffffff", width=2, tags=t)
        self.create_text(bx, by, text=self.car_name, fill="#ffffff", font=("Helvetica", 22, "bold"), tags=t)
        tx = bx + r + 18
        self.create_text(tx, y0 + 22, anchor="w", text=f"{p.src}  →  {p.target}", fill=KEY_TEXT,
                         font=("Helvetica", 13, "bold"), tags=t)
        if p.state == PassengerState.WAITING:
            eta = max(0.0, p.request_time + (p.predicted_wait or 0.0) - now)
            self.create_text(tx, y0 + 50, anchor="w", text=f"Go to elevator {self.car_name}", fill=col,
                             font=("Helvetica", 16, "bold"), tags=t)
            self.create_text(tx, y0 + 78, anchor="w",
                             text=f"arriving in ~{eta:4.0f} s   (waiting {now - p.request_time:4.0f} s)",
                             fill=KEY_TEXT, font=("Menlo", 11), tags=t)
            self.create_text(tx, y0 + 98, anchor="w",
                             text=f"predicted trip {p.predicted_journey or 0:.0f} s", fill=UI_MUTED,
                             font=("Menlo", 10), tags=t)
        elif p.state == PassengerState.RIDING:
            pred_arr = p.request_time + (p.predicted_journey or 0.0)
            self.create_text(tx, y0 + 50, anchor="w", text="Riding…", fill="#74c0fc",
                             font=("Helvetica", 16, "bold"), tags=t)
            self.create_text(tx, y0 + 78, anchor="w",
                             text=f"waited {p.wait_time:.1f} s · arrival in ~{max(0.0, pred_arr - now):.0f} s",
                             fill=KEY_TEXT, font=("Menlo", 11), tags=t)
        elif p.state == PassengerState.DELIVERED:
            self.create_text(tx, y0 + 50, anchor="w", text="Arrived ✔", fill="#69db7c",
                             font=("Helvetica", 16, "bold"), tags=t)
            self.create_text(tx, y0 + 78, anchor="w",
                             text=f"wait {p.wait_time:.1f} s · journey {p.journey_time:.1f} s", fill=KEY_TEXT,
                             font=("Menlo", 11), tags=t)
            err = (p.journey_time or 0.0) - (p.predicted_journey or 0.0)
            self.create_text(tx, y0 + 98, anchor="w", text=f"prediction error {err:+.1f} s", fill=UI_MUTED,
                             font=("Menlo", 10), tags=t)
        else:
            self.create_text(tx, y0 + 50, anchor="w", text="Car was full - calling again", fill="#ffa94d",
                             font=("Helvetica", 14, "bold"), tags=t)

    # --------------------------------------------------------- drawing
    def _draw_frame(self) -> None:
        self.delete("frame")
        t = "frame"
        self.create_rectangle(8, 6, self.W - 8, self.H - 6, fill=BEZEL, outline="#2b3440", width=2, tags=t)
        self.create_rectangle(18, 16, self.W - 18, self.H - 16, fill=SCREEN, outline="", tags=t)
        self.create_rectangle(18, 16, self.W - 18, 46, fill="#14456e", outline="", tags=t)
        self.create_text(30, 31, anchor="w", text="DESTINATION CONTROL", fill="#a5d8ff",
                         font=("Helvetica", 11, "bold"), tags=t)
        self.create_oval(self.W - 40, 25, self.W - 28, 37, fill="#40c057", outline="", tags=t)   # status LED
        # source selector
        self.create_text(30, 70, anchor="w", text="You are on floor", fill=KEY_TEXT, font=("Helvetica", 13),
                         tags=t)
        cx = self.W - 110
        self.create_rectangle(cx - 34, 54, cx + 34, 88, fill="#000000", outline="#ffb000", width=2, tags=t)
        label = "L" if self.source == self.lobby else str(self.source)
        self.create_text(cx, 71, text=label, fill="#ffb000", font=("Menlo", 20, "bold"), tags=t)
        for dx, sym, step in ((-58, "◀", -1), (58, "▶", 1)):
            tag = f"src{step}"
            self.create_oval(cx + dx - 14, 57, cx + dx + 14, 85, fill=KEY, outline="", tags=(t, tag))
            self.create_text(cx + dx, 71, text=sym, fill=KEY_TEXT, font=("Helvetica", 12, "bold"), tags=(t, tag))
            self.tag_bind(tag, "<Button-1>", lambda e, s=step: self._step_source(s))
        self.create_text(30, 102, anchor="w", text="Where are you going?", fill="#74c0fc",
                         font=("Helvetica", 11, "bold"), tags=t)

    def _draw_keys(self) -> None:
        self.delete("keys")
        n = len(self.floors)
        rows = (n + self.cols - 1) // self.cols
        span = self.cols * self.key_pitch
        left = (self.W - span) / 2 + self.key_pitch / 2
        self._key_pos.clear()
        for k, f in enumerate(self.floors):          # lowest floor bottom-left, like the building
            row, col = divmod(k, self.cols)
            x = left + col * self.key_pitch
            y = self.keys_top + (rows - 1 - row) * self.key_pitch + self.key_r
            self._key_pos[f] = (x, y)
            self._draw_key(f)

    def _draw_key(self, f: int) -> None:
        tag = f"key{f}"
        self.delete(tag)
        x, y = self._key_pos[f]
        r = self.key_r
        here = f == self.source
        ok = f in self.reachable and not here
        fill = "#3b2f00" if here else (KEY_HOVER if f == self._hover and ok else (KEY if ok else KEY_DISABLED))
        ring = "#ffb000" if here else ("#4dabf7" if ok else "#22303d")
        self.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=ring, width=2, tags=("keys", tag))
        label = "L" if f == self.lobby else str(f)
        self.create_text(x, y, text=label, fill="#ffb000" if here else (KEY_TEXT if ok else "#4b5d6e"),
                         font=("Helvetica", max(9, int(r * 0.62)), "bold"), tags=("keys", tag))

    # ------------------------------------------------------------ input
    def _key_at(self, x: float, y: float) -> int | None:
        r2 = self.key_r ** 2
        for f, (kx, ky) in self._key_pos.items():
            if (x - kx) ** 2 + (y - ky) ** 2 <= r2:
                return f
        return None

    def _set_hover(self, f: int | None) -> None:
        if f == self._hover:
            return
        old, self._hover = self._hover, f
        for g in (old, f):
            if g is not None:
                self._draw_key(g)
        self.configure(cursor="hand2" if f is not None and f in self.reachable and f != self.source else "")

    def _motion(self, ev) -> None:
        self._set_hover(self._key_at(ev.x, ev.y))

    def _click(self, ev) -> None:
        f = self._key_at(ev.x, ev.y)
        if f is not None and f != self.source and f in self.reachable:
            self.on_call(f)

    def _step_source(self, step: int) -> None:
        i = self.floors.index(self.source) + step
        if 0 <= i < len(self.floors):
            self.on_source(self.floors[i])
