"""A Wi-Fi picker like the macOS menu: the networks the BOARD sees, a password field and a Connect button.

Used by the "Same Wi-Fi" and "USB cable" tabs of the connect window. A thin view: what a choice means
(open, enterprise, needs a password) is decided by ``connect_presenter.network_choice``.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from ..board.protocol import ScanNetwork
from .connect_presenter import BAND_NOTE, network_choice, network_label
from .theme import UI_CARD, UI_MUTED, UI_TEXT

WRAP = 460


class NetworkPicker(ttk.Frame):
    """Scan button + list + password (show/hide) + "Other network…" for hidden names + Connect."""

    def __init__(self, parent, on_scan: Callable[[], None], on_connect: Callable[[str, str], None],
                 connect_text: str):
        super().__init__(parent)
        self._on_connect = on_connect
        self._networks: list[ScanNetwork] = []
        self._busy = False
        self.ssid, self.password = tk.StringVar(), tk.StringVar()
        self.other, self.show = tk.BooleanVar(value=False), tk.BooleanVar(value=False)

        top = ttk.Frame(self)
        top.pack(fill=tk.X)
        ttk.Label(top, text="Networks the board can see").pack(side=tk.LEFT)
        self.btn_scan = ttk.Button(top, text="Scan", command=on_scan)
        self.btn_scan.pack(side=tk.RIGHT)
        self.listbox = tk.Listbox(self, height=6, width=52, bg=UI_CARD, fg=UI_TEXT, borderwidth=0,
                                  highlightthickness=0, selectbackground="#1c4f7c", exportselection=False,
                                  font=("Menlo", 11) if tk.TkVersion >= 8.6 else None)
        self.listbox.pack(fill=tk.X, pady=(4, 2))
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._update())
        self.note = ttk.Label(self, text="", style="Muted.TLabel", wraplength=WRAP, justify=tk.LEFT)
        self.note.pack(anchor=tk.W)

        ttk.Checkbutton(self, text="Other network… (hidden name)", variable=self.other,
                        command=self._toggle_other).pack(anchor=tk.W, pady=(4, 0))
        grid = ttk.Frame(self)
        grid.pack(anchor=tk.W, pady=(2, 4))
        self.lbl_name = ttk.Label(grid, text="Wi-Fi name")
        self.ent_name = ttk.Entry(grid, textvariable=self.ssid, width=28)
        ttk.Label(grid, text="Password").grid(row=1, column=0, sticky=tk.W)
        self.ent_pass = ttk.Entry(grid, textvariable=self.password, show="•", width=28)
        self.ent_pass.grid(row=1, column=1, padx=6, pady=2)
        self.chk_show = ttk.Checkbutton(grid, text="Show", variable=self.show, command=self._toggle_show)
        self.chk_show.grid(row=1, column=2)
        self._grid = grid

        self.btn_connect = ttk.Button(self, text=connect_text, command=self._connect)
        self.btn_connect.pack(anchor=tk.W)
        ttk.Label(self, text=BAND_NOTE, style="Muted.TLabel", wraplength=WRAP, justify=tk.LEFT).pack(
            anchor=tk.W, pady=(6, 0))
        self.buttons = [self.btn_scan]
        self._update()

    # ------------------------------------------------------------ public
    def set_networks(self, networks: list[ScanNetwork]) -> None:
        """Show a fresh scan; keeps the selection when the same network is still there."""
        keep = self._selected().ssid if self._selected() else None
        self._networks = networks
        self.listbox.delete(0, tk.END)
        for i, net in enumerate(networks):
            self.listbox.insert(tk.END, network_label(net))
            if net.is_enterprise:
                self.listbox.itemconfigure(i, fg=UI_MUTED, selectforeground=UI_MUTED)
            if net.ssid == keep:
                self.listbox.selection_set(i)
        self._update()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update()

    # ------------------------------------------------------------ internals
    def _selected(self) -> ScanNetwork | None:
        sel = self.listbox.curselection()
        return self._networks[sel[0]] if sel and not self.other.get() and sel[0] < len(self._networks) else None

    def _toggle_other(self) -> None:
        if self.other.get():
            self.listbox.selection_clear(0, tk.END)
            self.lbl_name.grid(row=0, column=0, sticky=tk.W)
            self.ent_name.grid(row=0, column=1, padx=6, pady=2, columnspan=2, sticky=tk.W)
        else:
            self.lbl_name.grid_remove()
            self.ent_name.grid_remove()
        self._update()

    def _toggle_show(self) -> None:
        self.ent_pass.configure(show="" if self.show.get() else "•")

    def _update(self) -> None:
        net = self._selected()
        if self.other.get():
            needs_password, joinable, note = True, True, "Type the exact name of the network."
        else:
            choice = network_choice(net)
            needs_password, joinable, note = choice.needs_password, choice.joinable, choice.note
            if net is None:
                note = "Press Scan, then pick your network."
        self.note.configure(text=note)
        state = "!disabled" if needs_password and not self._busy else "disabled"
        self.ent_pass.state([state])
        self.chk_show.state([state])
        if not needs_password:
            self.password.set("")
        self.btn_connect.state(["!disabled" if joinable and not self._busy else "disabled"])
        self.btn_scan.state(["disabled" if self._busy else "!disabled"])

    def _connect(self) -> None:
        net = self._selected()
        if self.other.get():
            self._on_connect(self.ssid.get(), self.password.get())
        elif net is not None:
            self._on_connect(net.ssid, self.password.get() if not net.is_open else "")
