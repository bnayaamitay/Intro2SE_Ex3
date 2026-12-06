"""Export a Tk canvas to SVG (used by the GUI "Snapshot" button and by the docs).

Supports the item types the GUI draws: rectangle, oval, line, polygon, arc, text.
Stipple patterns become 50 % opacity.
"""

from __future__ import annotations

import math
from xml.sax.saxutils import escape


def _color(c, value: str) -> str:
    if not value:
        return "none"
    if value.startswith("#") and len(value) == 7:
        return value
    r, g, b = c.winfo_rgb(value)
    return "#%02x%02x%02x" % (r // 256, g // 256, b // 256)


def _opt(c, item, name: str) -> str:
    try:
        return c.itemcget(item, name)
    except Exception:  # noqa: BLE001 - option not valid for this item type
        return ""


def canvas_to_svg(c) -> str:
    c.update_idletasks()
    w, h = c.winfo_width(), c.winfo_height()
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
           f'<rect width="{w}" height="{h}" fill="{_color(c, c.cget("bg"))}"/>']
    for item in c.find_all():
        if _opt(c, item, "state") == "hidden":
            continue
        kind = c.type(item)
        xy = c.coords(item)
        fill = _color(c, _opt(c, item, "fill"))
        outline = _color(c, _opt(c, item, "outline")) if kind not in ("line", "text") else "none"
        width = _opt(c, item, "width") or "1"
        op = ' opacity="0.5"' if _opt(c, item, "stipple") else ""
        if kind == "rectangle":
            x0, y0, x1, y1 = xy
            out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" '
                       f'fill="{fill}" stroke="{outline}" stroke-width="{width}"{op}/>')
        elif kind == "oval":
            x0, y0, x1, y1 = xy
            out.append(f'<ellipse cx="{(x0 + x1) / 2:.1f}" cy="{(y0 + y1) / 2:.1f}" rx="{(x1 - x0) / 2:.1f}" '
                       f'ry="{(y1 - y0) / 2:.1f}" fill="{fill}" stroke="{outline}" stroke-width="{width}"{op}/>')
        elif kind == "line":
            pts = " ".join(f"{xy[i]:.1f},{xy[i + 1]:.1f}" for i in range(0, len(xy), 2))
            cap = "round" if _opt(c, item, "capstyle") == "round" else "butt"
            out.append(f'<polyline points="{pts}" fill="none" stroke="{fill}" stroke-width="{width}" '
                       f'stroke-linecap="{cap}"{op}/>')
        elif kind == "polygon":
            pts = " ".join(f"{xy[i]:.1f},{xy[i + 1]:.1f}" for i in range(0, len(xy), 2))
            out.append(f'<polygon points="{pts}" fill="{fill}" stroke="{outline}" stroke-width="{width}"{op}/>')
        elif kind == "arc":
            x0, y0, x1, y1 = xy
            cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
            start = math.radians(float(_opt(c, item, "start") or 0))
            ext = math.radians(float(_opt(c, item, "extent") or 90))
            sx, sy = cx + rx * math.cos(start), cy - ry * math.sin(start)
            ex, ey = cx + rx * math.cos(start + ext), cy - ry * math.sin(start + ext)
            large = 1 if abs(ext) > math.pi else 0
            sweep = 0 if ext > 0 else 1
            style = _opt(c, item, "style")
            d = f"M{sx:.1f},{sy:.1f} A{rx:.1f},{ry:.1f} 0 {large} {sweep} {ex:.1f},{ey:.1f}"
            if style == "pieslice":
                d += f" L{cx:.1f},{cy:.1f} Z"
            elif style == "chord":
                d += " Z"
            out.append(f'<path d="{d}" fill="{fill if style != "arc" else "none"}" stroke="{outline}"{op}/>')
        elif kind == "text":
            x, y = xy
            font = c.tk.splitlist(c.tk.call("font", "actual", _opt(c, item, "font")))
            fd = dict(zip(font[::2], font[1::2]))
            size = abs(int(fd.get("-size", 10)))
            weight = "bold" if fd.get("-weight") == "bold" else "normal"
            family = fd.get("-family", "Helvetica")
            anchor = _opt(c, item, "anchor") or "center"
            ta = "start" if "w" in anchor else ("end" if "e" in anchor else "middle")
            dy = size * 0.35
            if anchor.startswith("n"):
                dy = size * 0.9
            elif anchor.startswith("s"):
                dy = -size * 0.15
            out.append(f'<text x="{x:.1f}" y="{y + dy:.1f}" fill="{fill}" font-family="{escape(family)}" '
                       f'font-size="{size}" font-weight="{weight}" text-anchor="{ta}">'
                       f'{escape(_opt(c, item, "text"))}</text>')
    out.append("</svg>")
    return "\n".join(out)
