"""The "Connect to ESP32" window: three ways to link the board, all from here.

1. Same Wi-Fi     - give the board your network (name + password); it joins and the simulator finds it.
2. Board hotspot  - the board broadcasts its own Wi-Fi; join it from this computer.
3. USB cable      - setup / fallback channel when the board is not on any network yet.

A thin view: the logic is in ``ConnectPresenter``.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from ..board.channel import serial_available
from ..board.discovery import AP_HOST, AP_PASSWORD, AP_SSID, BoardInfo
from ..board.protocol import ScanNetwork
from .connect_presenter import ConnectPresenter
from .network_picker import NetworkPicker
from .theme import UI_BG, UI_CARD, UI_TEXT
from .widgets import LEVEL_COLOURS, StatusPill

WRAP = 480


class ConnectDialog(tk.Toplevel):
    """Collects the user's choices; the app owns the real link (``app.session``)."""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Connect to the ESP32")
        self.configure(bg=UI_BG, padx=16, pady=12)
        self.transient(app.root)
        self.resizable(False, False)
        self.host = tk.StringVar(value=app.session.host if app.session.host != AP_HOST else "")
        self.presenter = ConnectPresenter(app.session, app.provisioner, app.host_wifi, app.ui, self,
                                          app.session.port, app.store)
        self._boards: list[BoardInfo] = []
        self._pickers: list[NetworkPicker] = []
        self._actions: list[ttk.Button] = []
        self._busy = False
        self._build()
        self.refresh()
        if self.presenter.scan_available():
            self.presenter.scan()           # the board's network list is ready when the window opens

    # ------------------------------------------------------------ layout
    def _note(self, parent, text: str) -> ttk.Label:
        return ttk.Label(parent, text=text, style="Muted.TLabel", wraplength=WRAP, justify=tk.LEFT)

    def _action(self, parent, text: str, command, **pack) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        button.pack(**pack)
        self._actions.append(button)
        return button

    def _build(self) -> None:
        self.pill = StatusPill(self, style="Head.TLabel", bg=UI_BG, wraplength=WRAP)
        self.pill.pack(anchor=tk.W)
        tabs = ttk.Notebook(self)
        tabs.pack(fill=tk.X, pady=(8, 0))
        for builder, title in ((self._tab_wifi, "Same Wi-Fi"), (self._tab_hotspot, "Board hotspot"),
                               (self._tab_usb, "USB cable")):
            page = ttk.Frame(tabs, padding=10)
            tabs.add(page, text=title)
            builder(page)

        ttk.Separator(self).pack(fill=tk.X, pady=10)
        row = ttk.Frame(self)
        row.pack(fill=tk.X)
        ttk.Label(row, text="Board address").pack(side=tk.LEFT)
        ttk.Entry(row, textvariable=self.host, width=18).pack(side=tk.LEFT, padx=6)
        self.btn_connect = ttk.Button(row, text="Connect", style="Accent.TButton", command=self._connect)
        self.btn_connect.pack(side=tk.LEFT)
        self._action(row, "🔍 Find boards", self.presenter.find, side=tk.LEFT, padx=6)
        self.found = tk.Listbox(self, height=3, bg=UI_CARD, fg=UI_TEXT, borderwidth=0, highlightthickness=0,
                                selectbackground="#1c4f7c", exportselection=False)
        self.found.pack(fill=tk.X, pady=(6, 0))
        self.found.bind("<<ListboxSelect>>", self._pick)

        self.msg = ttk.Label(self, text="", wraplength=WRAP, justify=tk.LEFT)
        self.msg.pack(anchor=tk.W, pady=(8, 0))
        btns = ttk.Frame(self, padding=(0, 8, 0, 0))
        btns.pack(fill=tk.X)
        self.btn_disc = ttk.Button(btns, text="Disconnect", command=self.presenter.disconnect)
        self.btn_disc.pack(side=tk.LEFT)
        self._action(btns, "Forget board's saved Wi-Fi", lambda: self.presenter.forget_network(self._auto_usb()),
                     side=tk.LEFT, padx=6)
        ttk.Button(btns, text="Close", command=self.destroy).pack(side=tk.RIGHT)
        self.btn_cancel = ttk.Button(btns, text="Cancel", command=self.presenter.cancel)
        self.btn_cancel.state(["disabled"])
        self.btn_cancel.pack(side=tk.RIGHT, padx=6)

    def _tab_wifi(self, page) -> None:
        self._note(page, "Pick a network the board can see (no typing); it joins and this computer must be on "
                         "the same one. Plug the board in with USB, or first join the board's own hotspot "
                         "(next tab) so the simulator can reach it.").pack(anchor=tk.W)
        self._picker(page, lambda ssid, password: self.presenter.join_wifi(ssid, password, self._auto_usb()),
                     "Connect board to this Wi-Fi", lambda: self.presenter.scan())

    def _picker(self, page, on_connect, text: str, on_scan) -> None:
        picker = NetworkPicker(page, on_scan, on_connect, text)
        picker.pack(anchor=tk.W, fill=tk.X, pady=(6, 0))
        self._pickers.append(picker)
        self._actions.extend(picker.buttons)

    def _tab_hotspot(self, page) -> None:
        self._note(page, "No Wi-Fi around? Let the board broadcast its own network and join it from this "
                         "computer.").pack(anchor=tk.W)
        self._action(page, "Make the board broadcast its own Wi-Fi",
                     lambda: self.presenter.start_hotspot(self._auto_usb()), anchor=tk.W, pady=(6, 4))
        self.card = self._note(page, f"Network:  {AP_SSID}\nPassword:  {AP_PASSWORD}\nBoard address:  {AP_HOST}")
        self.card.pack(anchor=tk.W, pady=(0, 4))
        self._note(page, "While joined to the board, this computer has no internet; switch back to your Wi-Fi "
                         "afterwards.").pack(anchor=tk.W)
        if self.presenter.can_switch_computer_wifi():
            self._action(page, "Join it for me (macOS)", self._join_hotspot, anchor=tk.W, pady=(6, 0))

    def _tab_usb(self, page) -> None:
        ports = self.presenter.usb_ports()
        if not serial_available():
            hint = "USB needs the optional 'pyserial' package:  pip install pyserial"
        elif ports:
            hint = f"Board found on {ports[0]}."
        else:
            hint = "No board found on USB. Plug it in with a data cable."
        self._note(page, "Setup / fallback: pick the Wi-Fi over the cable. "
                         "The demo itself runs over Wi-Fi.").pack(anchor=tk.W)
        self._note(page, hint).pack(anchor=tk.W, pady=(4, 0))
        self._picker(page, lambda ssid, password: self.presenter.join_wifi(ssid, password, True),
                     "Connect board to this Wi-Fi (USB)", lambda: self.presenter.scan(True))
        self._action(page, "Start the board hotspot (USB)", lambda: self.presenter.start_hotspot(True),
                     anchor=tk.W, pady=(4, 0))

    # ------------------------------------------------------------ behaviour
    def _auto_usb(self) -> bool:
        return self.presenter.usb_ready()

    def _join_hotspot(self) -> None:
        if messagebox.askokcancel("Join the board's Wi-Fi",
                                  "This computer will leave its current Wi-Fi and lose its internet until you "
                                  "switch back. The Wi-Fi password is passed to macOS 'networksetup'.\n\nContinue?",
                                  parent=self):
            self.presenter.join_board_hotspot()

    def _connect(self) -> None:
        self.presenter.connect(self.host.get())

    def _pick(self, _e=None) -> None:
        sel = self.found.curselection()
        if sel:
            self.host.set(self._boards[sel[0]].host)

    # ------------------------------------------------------------ ConnectView
    def show_status(self, text: str, level: str) -> None:
        if self.winfo_exists():
            self.msg.configure(text=text, foreground=LEVEL_COLOURS.get(level, UI_TEXT))

    def set_busy(self, busy: bool) -> None:
        if self.winfo_exists():
            self._busy = busy
            for picker in self._pickers:
                picker.set_busy(busy)
            for button in self._actions:
                button.state(["disabled" if busy else "!disabled"])
            self.btn_cancel.state(["!disabled" if busy else "disabled"])
            self.refresh()

    def show_boards(self, boards: list[BoardInfo]) -> None:
        self._boards = boards
        self.found.delete(0, tk.END)
        for b in boards:
            mark = "   (connected)" if b.connected else ""
            self.found.insert(tk.END, f"{b.host}   {b.device}   ({b.rtt_ms:.1f} ms){mark}")
        if boards:
            self.found.selection_set(0)
            self._pick()

    def show_networks(self, networks: list[ScanNetwork]) -> None:
        for picker in self._pickers:
            picker.set_networks(networks)

    def show_hotspot_card(self) -> None:
        self.card.configure(foreground=LEVEL_COLOURS["ok"])

    def refresh(self) -> None:
        """Mirror the link state (called by the app whenever it changes)."""
        if not self.winfo_exists():
            return
        session = self.app.session
        level, text = session.summary()
        self.pill.set(level, text)
        self.btn_connect.state(["disabled" if level == "busy" or self._busy else "!disabled"])
        can_disconnect = (session.connected or level == "busy") and not self._busy
        self.btn_disc.state(["!disabled" if can_disconnect else "disabled"])

    def destroy(self) -> None:
        self.presenter.close()
        super().destroy()
