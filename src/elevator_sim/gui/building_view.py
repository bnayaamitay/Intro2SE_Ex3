"""Animated cut-away view of the building.

* Sky with a day/night cycle (the simulated clock starts at 07:00), drifting clouds,
  stars at night, ground and an underground part for negative floors.
* Building section: concrete slabs, warm-lit corridors, a destination kiosk on every
  floor, plants, an exterior facade whose windows light up at night.
* Panoramic glass shafts with guide rails, landing sills on served floors (walled off
  on floors the car does not serve), hall lanterns, a counterweight that moves
  opposite to the car, hoist cables and a rotating traction sheave in the machine
  room, and an amber position indicator per car on the roof.
* People: every passenger walks from the kiosk to the door of the car the system
  assigned, waits there, is seen inside the car when the doors open, and walks away
  after arriving.  The kiosk user is highlighted ("YOU").

Drawing is split in two layers: ``static`` (rebuilt only on resize / reset / every few
simulated minutes for the sky) and ``dyn`` (rebuilt every frame).
"""

from __future__ import annotations

import math
import time
import tkinter as tk
from dataclasses import dataclass

from ..model import CarPhase, PassengerState
from . import sprites
from .theme import (LANTERN_DOWN, LANTERN_UP, LED_OFF, car_color, daylight, hashed, mix, shade,
                    sky_colors)

DAY_START_H = 7.0      # simulated t=0 is 07:00
WALK_S = 5.0           # simulated seconds to walk from the kiosk to the shaft door
EXIT_WALL_S = 1.8      # wall-clock seconds of the "walk away" animation


@dataclass
class Layout:
    w: float
    h: float
    lo: int                # lowest floor number
    hi: int
    row: float
    y_top: float           # top of the highest floor band
    y_ground: float        # ground line (bottom of the lobby floor)
    bx0: float             # building outline
    bx1: float
    hall0: float           # corridor
    hall1: float
    shaft0: float          # first shaft x
    shaft_w: float
    facade0: float         # exterior facade (windows)
    mach_top: float        # machine room top

    def y_of(self, floor: float) -> float:
        """Top y of the band of ``floor`` (float for moving cars)."""
        return self.y_top + (self.hi - floor) * self.row

    def shaft_x(self, i: int) -> float:
        return self.shaft0 + i * self.shaft_w

    def floor_at(self, y: float) -> int | None:
        if y < self.y_top or y > self.y_top + (self.hi - self.lo + 1) * self.row:
            return None
        return self.hi - int((y - self.y_top) // self.row)


class BuildingCanvas(tk.Canvas):
    def __init__(self, master, on_floor_click=None, **kw):
        super().__init__(master, highlightthickness=0, bg="#0b1020", **kw)
        self.sim = None
        self.selected_floor: int | None = None
        self.on_floor_click = on_floor_click
        self._static_key = None
        self._exits: list[tuple[float, int, int, float, float]] = []   # (wall t0, pid, floor, x from, x to)
        self._bubble: tuple[float, int, str, str] | None = None         # (wall t0, floor, text, color)
        self._clouds = [(hashed(i, 3) % 1000 / 1000.0, 0.08 + (hashed(i, 5) % 100) / 600.0,
                         0.6 + (hashed(i, 9) % 60) / 100.0) for i in range(5)]
        self.layout: Layout | None = None
        self.bind("<Button-1>", self._click)

    # ------------------------------------------------------------- public
    def attach(self, sim) -> None:
        self.sim = sim
        self._static_key = None
        self._exits.clear()
        self._bubble = None

    def notify_alight(self, pid: int, car_id: int, floor: int) -> None:
        L = self.layout
        if L is None:
            return
        x = L.shaft_x(car_id) + L.shaft_w / 2
        self._exits.append((time.perf_counter(), pid, floor, x, L.hall0 + 10))

    def show_ticket(self, floor: int, text: str, color: str) -> None:
        self._bubble = (time.perf_counter(), floor, text, color)

    def hour(self) -> float:
        return DAY_START_H + (self.sim.now if self.sim else 0.0) / 3600.0

    # ------------------------------------------------------------ layout
    def _layout(self) -> Layout:
        sim = self.sim
        w, h = max(self.winfo_width(), 640), max(self.winfo_height(), 420)
        floors = sim.cfg.floors
        lo, hi = floors[0], floors[-1]
        n = hi - lo + 1
        mach_top = 14.0
        y_top = 100.0
        bottom = 30.0
        row = (h - y_top - bottom) / n
        ground_floor = 0 if lo <= 0 <= hi else lo
        y_ground = y_top + (hi - ground_floor + 1) * row
        bx0, bx1 = 34.0, w - 34.0
        hall0 = bx0 + 46
        ncar = len(sim.elevators)
        hall_w = max(170.0, min(300.0, w * 0.2))
        hall1 = hall0 + hall_w
        avail = bx1 - 70 - hall1 - 8
        shaft_w = max(46.0, min(112.0, avail / ncar))
        shaft0 = hall1 + 8
        facade0 = shaft0 + ncar * shaft_w + 6
        bx1 = min(bx1, facade0 + 190)          # few cars: narrower building, more sky
        return Layout(w, h, lo, hi, row, y_top, y_ground, bx0, bx1, hall0, hall1, shaft0, shaft_w,
                      facade0, mach_top)

    # ------------------------------------------------------------ frame
    def redraw(self) -> None:
        if self.sim is None:
            return
        L = self._layout()
        self.layout = L
        bucket = int(self.hour() * 6)                     # sky refresh every 10 simulated minutes
        key = (L.w, L.h, id(self.sim), bucket, self.selected_floor)
        if key != self._static_key:
            self.delete("static")
            self._draw_static(L)
            self._static_key = key
        self.delete("dyn")
        self._draw_clouds(L)
        self._draw_dynamic(L)

    # ---------------------------------------------------------- static
    def _draw_static(self, L: Layout) -> None:
        sim = self.sim
        t = "static"
        hour = self.hour()
        top, horizon = sky_colors(hour)
        day = daylight(hour)
        # sky gradient
        steps = 28
        for k in range(steps):
            y0 = L.y_ground * k / steps
            y1 = L.y_ground * (k + 1) / steps + 1
            self.create_rectangle(0, y0, L.w, y1, fill=mix(top, horizon, k / (steps - 1)), outline="",
                                  tags=(t, "sky"))
        if day < 0.25:                                    # stars
            for k in range(70):
                sx = hashed(k, 11) % int(L.w)
                sy = hashed(k, 13) % int(max(1, L.y_ground * 0.7))
                r = 1 if k % 5 else 1.6
                self.create_oval(sx - r, sy - r, sx + r, sy + r, fill="#dfe8ff", outline="", tags=(t, "sky"))
        # sun / moon on an arc behind the building
        frac = ((hour - 6.0) % 24.0) / 13.0
        if 0 <= frac <= 1:
            cx = L.w * (0.1 + 0.8 * frac)
            cy = L.y_ground - math.sin(math.pi * frac) * (L.y_ground * 0.8) + 20
            self.create_oval(cx - 26, cy - 26, cx + 26, cy + 26, fill="#fff3b0", outline="", tags=(t, "sky"))
            self.create_oval(cx - 18, cy - 18, cx + 18, cy + 18, fill="#ffe066", outline="", tags=(t, "sky"))
        else:
            cx, cy = L.w * 0.86, 46
            self.create_oval(cx - 16, cy - 16, cx + 16, cy + 16, fill="#e9ecef", outline="", tags=(t, "sky"))
            self.create_oval(cx - 9, cy - 19, cx + 21, cy + 11, fill=top, outline="", tags=(t, "sky"))
        # ground / underground
        grass = mix("#1f3d1f", "#5a9e45", day)
        self.create_rectangle(0, L.y_ground, L.w, L.h, fill=mix("#2a2118", "#6b5236", 0.4 + 0.4 * day),
                              outline="", tags=t)
        self.create_rectangle(0, L.y_ground, L.w, L.y_ground + 6, fill=grass, outline="", tags=t)
        self.create_rectangle(0, L.y_ground + 6, L.bx0 - 4, L.y_ground + 12, fill="#8d8d8d", outline="", tags=t)
        # trees on both sides
        for tx in (L.bx0 - 18, L.bx1 + 18):
            self.create_rectangle(tx - 2, L.y_ground - 22, tx + 2, L.y_ground, fill="#5b3a1e", outline="", tags=t)
            self.create_oval(tx - 13, L.y_ground - 46, tx + 13, L.y_ground - 16,
                             fill=mix("#18361b", "#3f8f3a", day), outline="", tags=t)

        # building body
        y_bot = L.y_of(L.lo) + L.row
        self.create_rectangle(L.bx0 - 6, L.y_top - 10, L.bx1 + 6, y_bot + 6, fill="#6c737c", outline="#3d434a",
                              width=2, tags=t)
        self.create_text((L.hall0 + L.hall1) / 2, L.y_top - 32, text=sim.cfg.building.name.upper(),
                         fill="#f8f9fa", font=("Helvetica", 15, "bold"), tags=t)
        # machine room on the roof (above the shafts)
        mx0, mx1 = L.shaft0 - 4, L.shaft_x(len(sim.elevators)) + 2
        self.create_rectangle(mx0, L.mach_top, mx1, L.y_top - 10, fill="#4b525a", outline="#2b3036", width=2,
                              tags=t)
        self.create_line(L.facade0 + 30, L.y_top - 10, L.facade0 + 30, L.mach_top - 6, fill="#adb5bd", width=2,
                         tags=t)                                           # antenna
        self.create_oval(L.facade0 + 27, L.mach_top - 9, L.facade0 + 33, L.mach_top - 3,
                         fill="#ff4d4d" if day < 0.5 else "#a33", outline="", tags=t)

        served = [e.served for e in sim.elevators]
        floor_set = set(sim.cfg.floors)
        lobby = sim.cfg.lobby
        win_lit_p = 0.15 + 0.6 * (1 - day)
        for f in range(L.lo, L.hi + 1):
            y0 = L.y_of(f)
            y1 = y0 + L.row
            exists = f in floor_set
            under = f < (0 if L.lo <= 0 <= L.hi else L.lo)
            if f == lobby:
                wall = "#efe3cf"
            elif under:
                wall = "#c4c9cf"
            else:
                wall = "#f3ead9" if f % 2 else "#ece2cf"
            if not exists:
                wall = "#8a9097"
            # corridor
            self.create_rectangle(L.hall0, y0, L.hall1, y1, fill=wall, outline="", tags=t)
            if f == self.selected_floor:
                self.create_rectangle(L.hall0 + 1, y0 + 1, L.hall1 - 1, y1 - 2, outline="#ffb000", width=3,
                                      tags=t)
            # skirting + floor slab
            self.create_rectangle(L.hall0, y1 - max(2, L.row * 0.08), L.hall1, y1, fill=shade(wall, -0.25),
                                  outline="", tags=t)
            self.create_rectangle(L.bx0 - 6, y1 - 1.5, L.bx1 + 6, y1 + 1.5, fill="#4a5058", outline="", tags=t)
            # floor plate
            self.create_rectangle(L.bx0, y0 + L.row * 0.2, L.hall0 - 6, y1 - L.row * 0.2,
                                  fill="#ffb000" if f == self.selected_floor else "#2b3036", outline="", tags=t)
            if exists:
                label = "L" if f == lobby else str(f)
                self.create_text((L.bx0 + L.hall0 - 6) / 2, (y0 + y1) / 2, text=label,
                                 fill="#111" if f == self.selected_floor else "#f1f3f5",
                                 font=("Helvetica", max(8, min(13, int(L.row * 0.38))), "bold"), tags=t)
                # wall lamp, decoration, kiosk
                lx = L.hall0 + (L.hall1 - L.hall0) * 0.55
                self.create_oval(lx - 3, y0 + 3, lx + 3, y0 + 7, fill="#fff3bf", outline="", tags=t)
                if L.row > 18:
                    if f % 3 == 1:
                        sprites.plant(self, L.hall1 - 14, y1 - 2, L.row * 0.62, t)
                    elif f % 3 == 2 and not under:
                        px = L.hall0 + (L.hall1 - L.hall0) * 0.72
                        self.create_rectangle(px - L.row * 0.3, y0 + L.row * 0.22, px + L.row * 0.3,
                                              y0 + L.row * 0.55, fill="#5c7cfa", outline="#343a40", width=2, tags=t)
                    sprites.kiosk(self, L.hall0 + 22, y1 - 2, L.row * 0.85, f == self.selected_floor, t)
                if f == lobby:   # entrance doors
                    self.create_rectangle(L.bx0 - 6, y0 + L.row * 0.15, L.bx0 + 6, y1 - 2, fill="#a5d8ff",
                                          outline="#495057", tags=t)
            # exterior facade with windows
            fx0, fx1 = L.facade0, L.bx1
            self.create_rectangle(fx0, y0, fx1, y1, fill="#7b838c" if not under else "#5a6067", outline="", tags=t)
            nwin = max(1, int((fx1 - fx0 - 8) // 22))
            ww = (fx1 - fx0 - 8) / nwin
            for k in range(nwin):
                wx0 = fx0 + 4 + k * ww + 2
                lit = (hashed(f, k, int(hour)) % 1000) / 1000.0 < win_lit_p
                glass = "#ffe8a3" if lit and not under else mix("#1d2b3a", "#9fc5e8", day)
                if under:
                    glass = "#3b4148"
                self.create_rectangle(wx0, y0 + L.row * 0.18, wx0 + ww - 4, y1 - L.row * 0.22, fill=glass,
                                      outline="#4a5058", tags=t)
            # shafts at this floor
            for i, e in enumerate(sim.elevators):
                sx = L.shaft_x(i)
                self.create_rectangle(sx, y0, sx + L.shaft_w, y1, fill="#c9dde8" if not under else "#aebfca",
                                      outline="", tags=t)
                # glass reflection streak
                self.create_line(sx + L.shaft_w * 0.15, y1, sx + L.shaft_w * 0.32, y0, fill="#e3eff6", width=2,
                                 tags=t)
                if exists and f in served[i]:
                    # landing sill + door frame posts + unlit hall lanterns
                    self.create_rectangle(sx + 8, y1 - 3, sx + L.shaft_w - 8, y1, fill="#868e96", outline="", tags=t)
                    self.create_line(sx + 8, y0 + L.row * 0.12, sx + 8, y1, fill="#868e96", width=2, tags=t)
                    self.create_line(sx + L.shaft_w - 8, y0 + L.row * 0.12, sx + L.shaft_w - 8, y1, fill="#868e96",
                                     width=2, tags=t)
                else:
                    # no landing door on this floor: wall with hatching
                    self.create_rectangle(sx + 1, y0 + 1, sx + L.shaft_w - 1, y1 - 1, fill="#9aa3ab", outline="",
                                          stipple="gray50", tags=t)
            # vertical separators between shafts (concrete columns)
        for i in range(len(sim.elevators) + 1):
            sx = L.shaft_x(i)
            self.create_rectangle(sx - 2, L.y_top, sx + 2, y_bot, fill="#5a6168", outline="", tags=t)
        self.create_rectangle(L.hall1, L.y_top, L.shaft0 - 2, y_bot, fill="#5a6168", outline="", tags=t)
        # guide rails
        for i in range(len(sim.elevators)):
            sx = L.shaft_x(i)
            for rx in (sx + 5, sx + L.shaft_w - 5):
                self.create_line(rx, L.y_top, rx, y_bot, fill="#6c757d", width=1, tags=t)
        self.tag_lower("sky")

    # ----------------------------------------------------------- clouds
    def _draw_clouds(self, L: Layout) -> None:
        day = daylight(self.hour())
        col = mix("#3b4466", "#ffffff", day)
        wall = time.perf_counter()
        for k, (x0, yf, s) in enumerate(self._clouds):
            x = ((x0 + wall * 0.004 * (1 + k % 3)) % 1.3 - 0.15) * L.w
            sprites.cloud(self, x, L.y_ground * yf + 10, 14 * s, col, ("dyn", "cloud"))
        self.tag_raise("cloud", "sky")

    # ---------------------------------------------------------- dynamic
    def _draw_dynamic(self, L: Layout) -> None:
        sim = self.sim
        now = sim.now
        t = "dyn"
        ph = L.row * 0.7                                      # person height
        # ---- cars, counterweights, cables, sheaves, indicators
        for i, e in enumerate(sim.elevators):
            col = car_color(i)
            sx = L.shaft_x(i)
            pos, vel = e.position(now)
            yb = L.y_of(pos)
            cy0, cy1 = yb + L.row * 0.08, yb + L.row - 2
            half_w = min(L.shaft_w / 2 - 10, (cy1 - cy0) * 0.68)
            cx0, cx1 = sx + L.shaft_w / 2 - half_w, sx + L.shaft_w / 2 + half_w
            mid = (cx0 + cx1) / 2
            sheave_y = L.y_top - 30
            sr = min(13.0, L.shaft_w * 0.13)
            # counterweight: mirror position
            y_cw = L.y_of(L.hi + L.lo - pos) + L.row * 0.25
            cwx = sx + L.shaft_w - 9
            self.create_rectangle(cwx - 3, y_cw, cwx + 3, y_cw + L.row * 0.7, fill="#495057", outline="#212529",
                                  tags=t)
            # cables
            self.create_line(mid, sheave_y, mid, cy0 - 4, fill="#343a40", width=1, tags=t)
            self.create_line(mid + 2, sheave_y, mid + 2, cy0 - 4, fill="#343a40", width=1, tags=t)
            self.create_line(cwx, sheave_y + sr * 0.6, cwx, y_cw, fill="#343a40", width=1, tags=t)
            # planned stops: small glowing markers beside the shaft
            for s in e.plan:
                ys = L.y_of(s.floor) + L.row / 2
                self.create_oval(sx + 3, ys - 3, sx + 9, ys + 3, fill=col, outline="#ffffff", tags=t)
            if e.park_target is not None:
                yp = L.y_of(e.park_target) + L.row / 2
                self.create_text(sx + L.shaft_w - 16, yp, text="P", fill=col, font=("Helvetica", 9, "bold"),
                                 tags=t)
            door = _door_fraction(e, now)
            riders = sorted(e.onboard)
            sprites.car(self, cx0, cy0, cx1, cy1, col, door, door > 0, riders, e.name, t)
            if abs(vel) > 0.05 and L.row > 16:              # motion streaks
                ys = cy1 + 4 if vel > 0 else cy0 - 8
                for k in range(3):
                    self.create_line(cx0 + 6 + k * (cx1 - cx0 - 12) / 2, ys, cx0 + 6 + k * (cx1 - cx0 - 12) / 2,
                                     ys + (6 if vel > 0 else -6) * min(1.0, abs(vel)), fill=shade(col, 0.4),
                                     tags=t)
            # hall lantern at the floor being served
            if e.in_door_phase:
                d = _next_direction(e, sim)
                lx = min(cx1 + 7, sx + L.shaft_w - 14)
                ly = L.y_of(e.floor) + L.row * 0.35
                self.create_rectangle(lx - 5, ly - 6, lx + 5, ly + 14, fill="#212529", outline="", tags=t)
                sprites.arrow(self, lx, ly, 3.5, True, LANTERN_UP if d > 0 else "#1f3d2a", t)
                sprites.arrow(self, lx, ly + 9, 3.5, False, LANTERN_DOWN if d < 0 else "#3d1f1f", t)
            # machine room: sheave + amber indicator
            sprites.sheave(self, mid, sheave_y, sr, pos * 2.4, col, t)
            ix0, ix1 = sx + 6, sx + L.shaft_w - 6
            iy0, iy1 = L.mach_top + 5, L.mach_top + 31
            self.create_rectangle(ix0, iy0, ix1, iy1, fill="#0d0d0d", outline=col, width=2, tags=t)
            shown = e.last_floor(now)
            label = "L" if shown == sim.cfg.lobby else str(shown)
            up = vel > 0.02
            down = vel < -0.02
            sprites.led_text(self, mid + 6, (iy0 + iy1) / 2, label, int(min(14, (iy1 - iy0) * 0.7)), t)
            ax = ix0 + 9
            sprites.arrow(self, ax, (iy0 + iy1) / 2 - 3, 3, True, "#ffb000" if up else LED_OFF, t)
            sprites.arrow(self, ax, (iy0 + iy1) / 2 + 4, 3, False, "#ffb000" if down else LED_OFF, t)

        # ---- people waiting at their car's door (walking in from the kiosk first)
        clusters: dict[tuple[int, int], list] = {}
        for p in sim.passengers.values():
            if p.state == PassengerState.WAITING:
                clusters.setdefault((p.src, -1 if p.car_id is None else p.car_id), []).append(p)
        kiosk_x = L.hall0 + 22
        for (floor, car_id), ps in clusters.items():
            ps.sort(key=lambda p: (not p.interactive, p.request_time, p.pid))
            yf = L.y_of(floor) + L.row - 3
            if car_id < 0:
                x_door = kiosk_x + 20
                span = 40.0
            else:
                x_door = L.shaft_x(car_id) + L.shaft_w / 2
                span = L.shaft_w - 22
            visible = ps[:8]
            for k, p in enumerate(reversed(visible)):
                idx = len(visible) - 1 - k
                slot = (idx - (len(visible) - 1) / 2) * min(ph * 0.42, span / max(1, len(visible)))
                tx = x_door + slot
                walk = min(1.0, max(0.0, (now - p.request_time) / WALK_S))
                ease = 1 - (1 - walk) ** 2
                x = kiosk_x + (tx - kiosk_x) * ease
                sprites.person(self, x, yf, ph, p.pid, t, you=p.interactive,
                               facing=1 if walk < 1 else 0, step=(now * 1.7) % 1 if walk < 1 else 0.0)
            if len(ps) > 8:
                self.create_text(x_door + span / 2 + 6, yf - ph * 0.6, text=f"+{len(ps) - 8}", fill="#212529",
                                 font=("Helvetica", 8, "bold"), tags=t)

        # ---- people walking away after arriving
        wall = time.perf_counter()
        keep = []
        for (t0, pid, floor, xa, xb) in self._exits:
            f = (wall - t0) / EXIT_WALL_S
            if f >= 1 or floor < L.lo or floor > L.hi:
                continue
            keep.append((t0, pid, floor, xa, xb))
            x = xa + (xb - xa) * f
            p = sim.passengers.get(pid)
            sprites.person(self, x, L.y_of(floor) + L.row - 3, ph, pid, t,
                           you=bool(p and p.interactive), facing=-1, step=(wall * 2.2) % 1)
        self._exits = keep[-80:]

        # ---- ticket bubble for the latest kiosk call
        if self._bubble is not None:
            t0, floor, text, col = self._bubble
            age = wall - t0
            if age > 6.0:
                self._bubble = None
            else:
                bx, by = kiosk_x + 8, L.y_of(floor) + 2
                self.create_rectangle(bx, by - 22, bx + 120, by - 2, fill="#ffffff", outline=col, width=2, tags=t)
                self.create_polygon(bx + 6, by - 2, bx + 16, by - 2, bx + 4, by + 6, fill="#ffffff", outline=col,
                                    tags=t)
                self.create_text(bx + 60, by - 12, text=text, fill=col, font=("Helvetica", 10, "bold"), tags=t)

        # ---- day clock
        hh = self.hour() % 24
        self.create_text(L.w - 14, 12, text=f"{int(hh):02d}:{int((hh % 1) * 60):02d}", anchor="ne",
                         fill="#ffffff", font=("Menlo", 18, "bold"), tags=t)

    # ------------------------------------------------------------ input
    def _click(self, ev) -> None:
        L = self.layout
        if L is None or self.on_floor_click is None:
            return
        f = L.floor_at(ev.y)
        if f is not None and f in self.sim.cfg.floors and ev.x < L.shaft0:
            self.on_floor_click(f)


def _door_fraction(car, now: float) -> float:
    span = max(1e-9, car.phase_end - car.phase_start)
    prog = min(1.0, max(0.0, (now - car.phase_start) / span))
    if car.phase == CarPhase.DOOR_OPENING:
        return prog
    if car.phase == CarPhase.DWELL:
        return 1.0
    if car.phase == CarPhase.DOOR_CLOSING:
        return 1.0 - prog
    return 0.0


def _next_direction(car, sim) -> int:
    """Direction the car will travel after the current stop (for the hall lantern)."""
    for s in car.plan:
        if s.floor != car.floor:
            return 1 if s.floor > car.floor else -1
    for pid in car.onboard:
        p = sim.passengers.get(pid)
        if p is not None and p.target != car.floor:
            return 1 if p.target > car.floor else -1
    return 0
