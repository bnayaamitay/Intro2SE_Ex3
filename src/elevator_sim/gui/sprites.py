"""Canvas drawing primitives: people, elevator cars, sheaves, clouds, LED digits.

Every function draws onto a ``tk.Canvas`` (or any object with the same
``create_*`` methods) and tags the items so the caller can delete a layer at once.
"""

from __future__ import annotations

import math

from .theme import HAIR, LED_ON, PANTS, SHIRTS, SKIN, hashed, shade


def person(c, x: float, y_feet: float, h: float, pid: int, tags, *, you: bool = False,
           facing: int = 0, step: float = 0.0, badge: str | None = None) -> None:
    """A small standing / walking person. ``h`` = total height in px.

    ``facing`` -1/0/+1 (left/front/right) shifts the head slightly; ``step`` in [0,1)
    animates the legs while walking.
    """
    k = hashed(pid, 7)
    skin = SKIN[k % len(SKIN)]
    shirt = SHIRTS[(k >> 4) % len(SHIRTS)]
    pants = PANTS[(k >> 9) % len(PANTS)]
    hair = HAIR[(k >> 13) % len(HAIR)]
    scale = 0.9 + ((k >> 17) % 5) * 0.05          # people differ in height
    h *= scale
    hr = h * 0.13                                   # head radius
    body_top = y_feet - h + 2 * hr
    hip = y_feet - h * 0.36
    sw = h * 0.17                                   # half shoulder width
    if you:
        c.create_oval(x - h * 0.42, y_feet - h * 0.08, x + h * 0.42, y_feet + h * 0.08,
                      fill="#ffe066", outline="", tags=tags)
    # legs
    swing = math.sin(step * 2 * math.pi) * h * 0.12 if step else 0.0
    lw = max(1.5, h * 0.07)
    c.create_line(x - sw * 0.35, hip, x - sw * 0.35 - swing, y_feet, fill=pants, width=lw,
                  capstyle="round", tags=tags)
    c.create_line(x + sw * 0.35, hip, x + sw * 0.35 + swing, y_feet, fill=pants, width=lw,
                  capstyle="round", tags=tags)
    # torso (rounded trapezoid)
    c.create_polygon(x - sw, body_top + hr * 0.3, x + sw, body_top + hr * 0.3, x + sw * 0.75, hip + 1,
                     x - sw * 0.75, hip + 1, fill=shirt, outline=shade(shirt, -0.35), smooth=False,
                     tags=tags)
    # head + hair
    hx = x + facing * hr * 0.25
    hy = body_top - hr * 0.55
    c.create_oval(hx - hr, hy - hr, hx + hr, hy + hr, fill=skin, outline=shade(skin, -0.3), tags=tags)
    c.create_arc(hx - hr, hy - hr, hx + hr, hy + hr, start=0, extent=180, fill=hair, outline="",
                 style="chord", tags=tags)
    if you:
        c.create_text(x, hy - hr - 7, text="YOU", fill="#ffd43b", font=("Helvetica", 8, "bold"), tags=tags)
    elif badge:
        c.create_text(x, hy - hr - 6, text=badge, fill="#ffffff", font=("Helvetica", 7, "bold"), tags=tags)


def head(c, x: float, y: float, r: float, pid: int, tags) -> None:
    """A passenger seen through the open car doors (head + shoulders)."""
    k = hashed(pid, 7)
    skin = SKIN[k % len(SKIN)]
    shirt = SHIRTS[(k >> 4) % len(SHIRTS)]
    hair = HAIR[(k >> 13) % len(HAIR)]
    c.create_arc(x - r * 1.5, y + r * 0.6, x + r * 1.5, y + r * 3.6, start=0, extent=180, fill=shirt,
                 outline="", style="chord", tags=tags)
    c.create_oval(x - r, y - r, x + r, y + r, fill=skin, outline="", tags=tags)
    c.create_arc(x - r, y - r, x + r, y + r, start=0, extent=180, fill=hair, outline="", style="chord",
                 tags=tags)


def car(c, x0: float, y0: float, x1: float, y1: float, color: str, door_open: float, lit: bool,
        riders: list[int], label: str, tags) -> None:
    """Elevator cabin seen from the landing: steel frame, interior, sliding doors."""
    w, h = x1 - x0, y1 - y0
    # sling / crosshead above the cabin
    c.create_rectangle(x0 + w * 0.1, y0 - 4, x1 - w * 0.1, y0, fill="#4a525c", outline="", tags=tags)
    # cabin shell
    c.create_rectangle(x0, y0, x1, y1, fill="#5c6670", outline="#2b3138", width=1, tags=tags)
    band = max(8.0, h * 0.26)
    c.create_rectangle(x0, y0, x1, y0 + band, fill=color, outline="", tags=tags)
    if band >= 7:
        c.create_text((x0 + x1) / 2, y0 + band / 2, text=label, fill="#ffffff",
                      font=("Helvetica", max(7, int(band * 0.78)), "bold"), tags=tags)
    ix0, iy0, ix1, iy1 = x0 + 3, y0 + band + 1, x1 - 3, y1 - 2
    # interior (visible when doors open)
    interior = "#fff1c1" if lit else "#d9cfae"
    c.create_rectangle(ix0, iy0, ix1, iy1, fill=interior, outline="", tags=tags)
    c.create_rectangle(ix0, iy1 - (iy1 - iy0) * 0.18, ix1, iy1, fill="#b9a27a", outline="", tags=tags)
    if door_open > 0.05 and riders:
        n = len(riders)
        r = max(2.2, min((iy1 - iy0) * 0.17, (ix1 - ix0) / (2.6 * min(n, 6) + 0.5)))
        per_row = max(1, int((ix1 - ix0) / (2.6 * r)))
        for k, pid in enumerate(riders[: per_row * 2]):
            row, col = divmod(k, per_row)
            cx = ix0 + 1.5 * r + col * 2.6 * r
            cy = iy0 + (iy1 - iy0) * (0.42 if row == 0 else 0.62)
            head(c, cx, cy, r, pid, tags)
    # doors: two brushed-steel panels sliding apart
    half = (ix1 - ix0) / 2
    gap = half * max(0.0, min(1.0, door_open))
    mid = (ix0 + ix1) / 2
    steel, steel_hi = "#b8c2cc", "#dde3e9"
    if gap < half - 0.5:
        c.create_rectangle(ix0, iy0, mid - gap, iy1, fill=steel, outline="#8a96a3", tags=tags)
        c.create_rectangle(mid + gap, iy0, ix1, iy1, fill=steel, outline="#8a96a3", tags=tags)
        if mid - gap - ix0 > 4:
            c.create_line(ix0 + 2, iy0 + 2, ix0 + 2, iy1 - 2, fill=steel_hi, tags=tags)
            c.create_line(mid + gap + 2, iy0 + 2, mid + gap + 2, iy1 - 2, fill=steel_hi, tags=tags)
    # load indicator (dots under the colour band)
    if riders and door_open <= 0.05 and h > 22:
        c.create_text(mid, (iy0 + iy1) / 2, text=str(len(riders)), fill="#2b3138",
                      font=("Helvetica", max(7, int(h * 0.22)), "bold"), tags=tags)


def sheave(c, x: float, y: float, r: float, angle: float, color: str, tags) -> None:
    """Traction sheave with spokes rotated by ``angle`` (radians)."""
    c.create_oval(x - r, y - r, x + r, y + r, fill="#3a424c", outline="#1e242a", width=2, tags=tags)
    c.create_oval(x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72, fill="#59636e", outline="",
                  tags=tags)
    for k in range(3):
        a = angle + k * math.pi / 3
        c.create_line(x - r * 0.7 * math.cos(a), y - r * 0.7 * math.sin(a), x + r * 0.7 * math.cos(a),
                      y + r * 0.7 * math.sin(a), fill="#c7cfd8", width=2, tags=tags)
    c.create_oval(x - r * 0.22, y - r * 0.22, x + r * 0.22, y + r * 0.22, fill=color, outline="", tags=tags)


def cloud(c, x: float, y: float, s: float, fill: str, tags) -> None:
    for dx, dy, r in ((0, 0, 1.0), (0.9, -0.35, 0.8), (1.7, 0.05, 0.9), (0.85, 0.25, 0.9)):
        c.create_oval(x + dx * s - r * s, y + dy * s - r * s * 0.7, x + dx * s + r * s,
                      y + dy * s + r * s * 0.7, fill=fill, outline="", tags=tags)


def led_text(c, x: float, y: float, text: str, size: int, tags, color: str = LED_ON,
             anchor: str = "center") -> None:
    """Dot-matrix style indicator text (bold mono with a soft glow)."""
    c.create_text(x + 1, y + 1, text=text, fill=shade(color, -0.75), font=("Menlo", size, "bold"),
                  anchor=anchor, tags=tags)
    c.create_text(x, y, text=text, fill=color, font=("Menlo", size, "bold"), anchor=anchor, tags=tags)


def arrow(c, x: float, y: float, s: float, up: bool, fill: str, tags, outline: str = "") -> None:
    if up:
        pts = (x, y - s, x + s, y + s * 0.6, x - s, y + s * 0.6)
    else:
        pts = (x, y + s, x + s, y - s * 0.6, x - s, y - s * 0.6)
    c.create_polygon(*pts, fill=fill, outline=outline, tags=tags)


def plant(c, x: float, y_floor: float, h: float, tags) -> None:
    c.create_polygon(x - h * 0.18, y_floor, x + h * 0.18, y_floor, x + h * 0.24, y_floor - h * 0.3,
                     x - h * 0.24, y_floor - h * 0.3, fill="#a0522d", outline="", tags=tags)
    for dx, dy, r in ((0, -0.62, 0.26), (-0.2, -0.48, 0.2), (0.2, -0.5, 0.21), (0.05, -0.8, 0.18)):
        c.create_oval(x + dx * h - r * h, y_floor + dy * h - r * h, x + dx * h + r * h, y_floor + dy * h + r * h,
                      fill="#3a8f3a", outline="#2d6e2d", tags=tags)


def kiosk(c, x: float, y_floor: float, h: float, glow: bool, tags) -> None:
    """Destination-dispatch terminal on a pedestal."""
    c.create_rectangle(x - h * 0.05, y_floor - h * 0.55, x + h * 0.05, y_floor, fill="#59636e", outline="",
                       tags=tags)
    c.create_rectangle(x - h * 0.16, y_floor - 2, x + h * 0.16, y_floor, fill="#3a424c", outline="", tags=tags)
    c.create_rectangle(x - h * 0.17, y_floor - h * 0.86, x + h * 0.17, y_floor - h * 0.52, fill="#20262d",
                       outline="#0e1114", tags=tags)
    c.create_rectangle(x - h * 0.13, y_floor - h * 0.82, x + h * 0.13, y_floor - h * 0.56,
                       fill="#7fd1ff" if glow else "#2d6b8f", outline="", tags=tags)
