"""Small reusable Tk widgets."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

from .theme import UI_BAD, UI_BG, UI_CARD, UI_GOOD, UI_MUTED, UI_PANEL, UI_TEXT, UI_WARN

LEVEL_COLOURS = {"ok": UI_GOOD, "busy": UI_WARN, "error": UI_BAD, "off": UI_MUTED}


class ScrollFrame(ttk.Frame):
    """A vertically scrollable column: put children into ``.inner``; nothing is ever cut off."""

    def __init__(self, master, width: int):
        super().__init__(master, width=width)
        self.canvas = tk.Canvas(self, bg=UI_BG, highlightthickness=0, width=width)
        bar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.inner = ttk.Frame(self.canvas, padding=(0, 0, 4, 0))
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        self.bind("<Enter>", self._grab_wheel)
        self.bind("<Leave>", self._release_wheel)

    def _grab_wheel(self, _e) -> None:
        self.bind_all("<MouseWheel>", self._wheel)
        self.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-2, "units"))
        self.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(2, "units"))

    def _release_wheel(self, e) -> None:
        under = self.winfo_containing(e.x_root, e.y_root)
        while under is not None:                  # <Leave> also fires when the pointer enters a child
            if under is self:
                return
            under = under.master
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.unbind_all(seq)

    def _wheel(self, e) -> None:
        if self.canvas.yview() == (0.0, 1.0):
            return
        step = -e.delta if sys.platform == "darwin" else -e.delta // 40
        self.canvas.yview_scroll(int(step), "units")


def ellipsize(text: str, max_chars: int) -> str:
    """``text`` cut to ``max_chars`` characters with a trailing ellipsis (``max_chars <= 0``: unchanged)."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max(1, max_chars - 1)].rstrip() + "…"


class Tooltip:
    """Shows ``text_fn()`` in a small floating label while the pointer is over ``widget``."""

    def __init__(self, widget: tk.Widget, text_fn):
        self._widget, self._text_fn, self._tip = widget, text_fn, None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _e=None) -> None:
        text = self._text_fn()
        if not text or self._tip is not None:
            return
        self._tip = tk.Toplevel(self._widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{self._widget.winfo_rootx() + 12}+{self._widget.winfo_rooty() + 24}")
        tk.Label(self._tip, text=text, bg=UI_CARD, fg=UI_TEXT, wraplength=520, justify=tk.LEFT,
                 padx=6, pady=3).pack()

    def _hide(self, _e=None) -> None:
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class StatusPill(ttk.Frame):
    """A coloured dot plus one line of text (connection status).

    With ``max_chars`` the text is cut with an ellipsis so it can never push the neighbouring buttons off the
    screen; the full text stays in ``full_text`` and in a tooltip.
    """

    def __init__(self, master, style: str = "Panel.TLabel", bg: str = UI_PANEL, wraplength: int = 0,
                 max_chars: int = 0):
        self.max_chars, self.full_text = max_chars, ""
        super().__init__(master, style="Panel.TFrame" if bg == UI_PANEL else "TFrame")
        self._dot = tk.Canvas(self, width=16, height=16, bg=bg, highlightthickness=0)
        self._dot.pack(side=tk.LEFT)
        self._oval = self._dot.create_oval(2, 2, 14, 14, fill=UI_MUTED, outline="")
        self.label = ttk.Label(self, style=style, wraplength=wraplength, justify=tk.LEFT)
        self.label.pack(side=tk.LEFT, padx=8)
        if max_chars:
            Tooltip(self.label, lambda: self.full_text if self.label.cget("text") != self.full_text else "")

    def set(self, level: str, text: str) -> None:
        colour = LEVEL_COLOURS.get(level, UI_MUTED)
        self._dot.itemconfigure(self._oval, fill=colour)
        self.full_text = text
        self.label.configure(text=ellipsize(text, self.max_chars), foreground=colour)


class FlowToolbar(ttk.Frame):
    """A toolbar that wraps onto more rows instead of clipping when the window is narrow."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self._row_style = kw.get("style", "TFrame")
        self._row_frames: list[ttk.Frame] = []
        self._items: list[tuple[tk.Widget, tuple[int, int]]] = []
        self._layout: list[list[int]] | None = None
        self.bind("<Configure>", lambda e: self._reflow(e.width))

    def add(self, widget: tk.Widget, padx: tuple[int, int] = (0, 8)) -> tk.Widget:
        """Append ``widget`` (a child of this toolbar) and return it."""
        self._items.append((widget, padx))
        self._layout = None
        widget.bind("<Configure>", lambda e: self.after_idle(self._reflow), add="+")   # its size may change later
        self.after_idle(self._reflow)
        return widget

    def _reflow(self, width: int | None = None) -> None:
        width = (width or self.winfo_width()) - 24            # the frame's own padding
        rows: list[list[int]] = [[]]
        used = 0
        for i, (w, padx) in enumerate(self._items):
            need = w.winfo_reqwidth() + sum(padx)
            if rows[-1] and used + need > width:
                rows.append([])
                used = 0
            rows[-1].append(i)
            used += need
        if rows == self._layout:
            return
        self._layout = rows
        for frame in self._row_frames:
            for w in frame.pack_slaves():
                w.pack_forget()
            frame.destroy()
        self._row_frames = []
        for row in rows:
            frame = ttk.Frame(self, style=self._row_style)
            frame.pack(side=tk.TOP, anchor=tk.W, fill=tk.X)
            self._row_frames.append(frame)
            for i in row:
                w, padx = self._items[i]
                w.pack(in_=frame, side=tk.LEFT, padx=padx, pady=2)
                w.lift()                                   # a row frame created later must not cover it
