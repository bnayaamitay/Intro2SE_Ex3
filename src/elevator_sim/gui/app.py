"""Interactive Tk GUI - a realistic, animated destination-dispatch building.

Left:   the building (``building_view.BuildingCanvas``): day/night sky, glass shafts,
        cars with sliding doors, counterweights, sheaves, hall lanterns, and people
        walking to the car they were assigned.  Click a floor to stand there.
Right:  the destination kiosk (``kiosk.Kiosk``): press where you want to go, see
        which car to take and how long it really took.  Below: your trips, live KPIs.
Bottom: event log and a live car-status table (cabin sensors).

Every call goes through the class contract: the simulator sends a ``Request`` to the
allocator (Python twin or the ESP32 over WiFi / its host build), gets a
``Response`` and reports ``ElevatorState`` after every stop.
"""

from __future__ import annotations

import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..board.discovery import AP_HOST, discover, load_last_known, save_last_known
from ..board.host_wifi import default_host_wifi
from ..board.provisioner import BoardProvisioner
from ..board.session import BoardSession, LinkState
from ..config import SimulationConfig
from ..contract import Request
from ..dispatch import create_allocator
from ..dispatch.remote import FirmwareOutdatedError, RemoteAllocator, check_firmware
from ..generator import PRESETS, RequestGenerator, with_preset
from ..model import Passenger, PassengerState
from ..simulator import SimEvent, Simulation
from .building_view import BuildingCanvas
from .connect_dialog import ConnectDialog
from .connection import ReplayError, UiQueue, load_replay
from .kiosk import Kiosk
from .theme import (
    UI_ACCENT,
    UI_BG,
    UI_BORDER,
    UI_CARD,
    UI_GOOD,
    UI_MUTED,
    UI_PANEL,
    UI_TEXT,
    UI_WARN,
    car_color,
)
from .widgets import FlowToolbar, ScrollFrame, StatusPill

ALLOCATORS = {"Python twin (local)": "none", "ESP32 over WiFi": "tcp", "ESP32 host build": "subprocess"}
LOCAL, ESP32_WIFI = "Python twin (local)", "ESP32 over WiFi"
TRAFFIC_OFF = "off"
STATUS_MAX_CHARS = 80                                      # link-bar status text; the rest is in the tooltip
SPEED_PRESETS = (1, 5, 10, 20, 40)


class ElevatorApp:
    def __init__(self, root: tk.Tk, cfg: SimulationConfig, algorithm: str | None = None,
                 transport: str | None = None, store: Path | None = None):
        self.root = root
        self.base_cfg = cfg
        self.cfg = cfg
        root.title(f"Smart Elevator · destination dispatch · {cfg.building.name}")
        width = min(1480, root.winfo_screenwidth() - 20)
        height = min(940, root.winfo_screenheight() - 90)
        root.geometry(f"{width}x{height}")
        root.minsize(min(1100, width), min(660, height))
        root.configure(bg=UI_BG)

        self.running = False
        self.speed = tk.DoubleVar(value=cfg.simulation.gui_default_speed)
        self.algorithm = tk.StringVar(value=algorithm or cfg.dispatcher.algorithm)
        # "tcp" starts local and connects in the background (see ``connect``), so the window opens at once
        start = next((k for k, v in ALLOCATORS.items() if v == transport and v != "tcp"), LOCAL)
        self.allocator_name = tk.StringVar(value=start)
        self.ui = UiQueue()                                  # mailbox: helper threads -> Tk thread
        self.store = store                                   # where the board's last address is remembered
        self.session = BoardSession(self.ui.post, cfg.remote.host, cfg.remote.port, cfg.remote.timeout_s)
        self.session.add_listener(self._session_changed)
        self.provisioner = BoardProvisioner(
            lambda hint: discover(self.session.port, hint or load_last_known(self.store), skip=[AP_HOST]))
        self.host_wifi = default_host_wifi()
        self.dialog: ConnectDialog | None = None
        self.waiting = False                                 # a request is with the board; sim time stands still
        self._remote_calls: set[str] = set()                 # kiosk requests sent to the board, not yet assigned
        self.traffic = tk.StringVar(value=TRAFFIC_OFF)
        self.parking = tk.BooleanVar(value=cfg.dispatcher.parking.enabled)
        self.src_floor = cfg.lobby
        self.my_trips: list[Passenger] = []
        self.sim: Simulation | None = None
        self._traffic_gen = 0
        self._last_wall = time.perf_counter()

        self._style()
        self._build_layout()
        self.reset()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<space>", lambda e: self.toggle_run())
        self.root.after(self.cfg.simulation.gui_tick_ms, self._tick)
        if transport == "tcp":
            self.root.after(150, lambda: self.connect(cfg.remote.host, cfg.remote.port))

    # ================================================================ style
    def _style(self) -> None:
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=UI_BG, foreground=UI_TEXT, fieldbackground=UI_CARD, bordercolor=UI_BORDER,
                    lightcolor=UI_PANEL, darkcolor=UI_PANEL, troughcolor=UI_CARD, focuscolor=UI_ACCENT)
        s.configure("TFrame", background=UI_BG)
        s.configure("Panel.TFrame", background=UI_PANEL)
        s.configure("TLabel", background=UI_BG, foreground=UI_TEXT)
        s.configure("Panel.TLabel", background=UI_PANEL, foreground=UI_TEXT)
        s.configure("Head.TLabel", background=UI_BG, foreground=UI_TEXT, font=("Helvetica", 13, "bold"))
        s.configure("Muted.TLabel", background=UI_BG, foreground=UI_MUTED)
        s.configure("Bar.TLabel", background=UI_PANEL, foreground=UI_MUTED)
        s.configure("TButton", background=UI_CARD, foreground=UI_TEXT, padding=(10, 4), borderwidth=1)
        s.map("TButton", background=[("active", "#2d3a48")])
        s.configure("Accent.TButton", background="#1c7ed6", foreground="#ffffff", padding=(12, 4))
        s.map("Accent.TButton", background=[("active", "#339af0")])
        s.configure("TCheckbutton", background=UI_PANEL, foreground=UI_TEXT)
        s.map("TCheckbutton", background=[("active", UI_PANEL)])
        s.configure("TCombobox", fieldbackground=UI_CARD, background=UI_CARD, foreground=UI_TEXT,
                    arrowcolor=UI_TEXT)
        s.map("TCombobox", fieldbackground=[("readonly", UI_CARD)], foreground=[("readonly", UI_TEXT)])
        s.configure("Horizontal.TScale", background=UI_PANEL, troughcolor=UI_CARD)
        s.configure("Treeview", background=UI_CARD, fieldbackground=UI_CARD, foreground=UI_TEXT, rowheight=22,
                    borderwidth=0)
        s.configure("Treeview.Heading", background=UI_PANEL, foreground=UI_MUTED, relief="flat",
                    font=("Helvetica", 10, "bold"))
        s.map("Treeview", background=[("selected", "#1c4f7c")])
        self.root.option_add("*TCombobox*Listbox.background", UI_CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", UI_TEXT)

    # ================================================================ layout
    def _build_layout(self) -> None:
        top = FlowToolbar(self.root, style="Panel.TFrame", padding=(10, 5))
        top.pack(side=tk.TOP, fill=tk.X)
        self.btn_run = top.add(ttk.Button(top, text="▶  Start", width=10, style="Accent.TButton",
                                          command=self.toggle_run))
        top.add(ttk.Button(top, text="⟲ Reset", command=self.reset))
        top.add(ttk.Button(top, text="📂 Load requests…", command=self.load_requests))
        more = ttk.Menubutton(top, text="More ▾")
        menu = tk.Menu(more, tearoff=False)
        menu.add_command(label="📷 Snapshot (SVG)…", command=self._snapshot)
        for x in SPEED_PRESETS:
            menu.add_command(label=f"Speed ×{x}", command=lambda x=x: self.speed.set(x))
        more["menu"] = menu
        top.add(more, padx=(0, 16))

        def unit(text, build):
            """A label plus its control, kept together when the toolbar wraps."""
            box = ttk.Frame(top, style="Panel.TFrame")
            ttk.Label(box, text=text, style="Bar.TLabel").pack(side=tk.LEFT, padx=(0, 4))
            build(box)
            top.add(box, padx=(0, 14))

        def speed_ctl(box):
            ttk.Scale(box, from_=0.5, to=40, variable=self.speed, length=130).pack(side=tk.LEFT)
            self.lbl_speed = ttk.Label(box, width=6, style="Panel.TLabel")
            self.lbl_speed.pack(side=tk.LEFT)

        def combo(var, width, values, on_pick):
            def build(box):
                cb = ttk.Combobox(box, textvariable=var, width=width, state="readonly", values=values)
                cb.pack(side=tk.LEFT)
                cb.bind("<<ComboboxSelected>>", lambda e: on_pick())
            return build

        unit("Speed", speed_ctl)
        unit("Algorithm", combo(self.algorithm, 11, ["mci", "greedy", "nearest", "round_robin"], self.reset))
        unit("Allocator", combo(self.allocator_name, 18, list(ALLOCATORS), self._allocator_chosen))
        unit("Traffic", combo(self.traffic, 10, [TRAFFIC_OFF, *sorted(PRESETS)], self._apply_traffic))
        top.add(ttk.Checkbutton(top, text="Smart parking", variable=self.parking, command=self.reset))
        self.lbl_clock = top.add(ttk.Label(top, style="Panel.TLabel", font=("Menlo", 12, "bold")))

        link_bar = ttk.Frame(self.root, style="Panel.TFrame", padding=(10, 4))
        link_bar.pack(side=tk.TOP, fill=tk.X, pady=(1, 0))
        self.btn_disconnect = ttk.Button(link_bar, text="Disconnect", command=self.disconnect)
        self.btn_disconnect.pack(side=tk.RIGHT)                # buttons first: a long status never pushes them out
        ttk.Button(link_bar, text="🔌 Connect to ESP32…", command=self.open_connect_dialog).pack(side=tk.RIGHT,
                                                                                               padx=6)
        self.pill = StatusPill(link_bar, max_chars=STATUS_MAX_CHARS)
        self.pill.pack(side=tk.LEFT)

        body = ttk.Frame(self.root)
        body.pack(fill=tk.BOTH, expand=True)
        self.side = ScrollFrame(body, width=452)
        self.side.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 6), pady=8)
        right = self.side.inner
        left = ttk.Frame(body, padding=(10, 8, 0, 8))
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        bottom = ttk.Frame(left)                      # packed first so a short window never hides it
        bottom.pack(side=tk.BOTTOM, fill=tk.X, pady=(6, 0))
        self.view = BuildingCanvas(left, on_floor_click=self._select_src)
        self.view.pack(fill=tk.BOTH, expand=True)
        self.log = tk.Listbox(bottom, height=7, width=30, font=("Menlo", 10), bg=UI_CARD, fg=UI_TEXT,
                              borderwidth=0, highlightthickness=0, selectbackground="#1c4f7c",
                              activestyle="none")
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        status_box = ttk.Frame(bottom)
        status_box.pack(side=tk.LEFT, fill=tk.Y, padx=(6, 0))
        status_box.grid_rowconfigure(0, weight=1)
        self.status = tk.Text(status_box, height=7, width=62, wrap="none", font=("Menlo", 10), bg=UI_CARD,
                              fg=UI_TEXT, borderwidth=0, highlightthickness=0, state="disabled")
        self.status.grid(row=0, column=0, sticky="nsew")
        sy = ttk.Scrollbar(status_box, orient=tk.VERTICAL, command=self.status.yview)
        sx = ttk.Scrollbar(status_box, orient=tk.HORIZONTAL, command=self.status.xview)
        self.status.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        for i in range(16):
            self.status.tag_configure(f"car{i}", foreground=car_color(i), font=("Menlo", 10, "bold"))
        self.status.tag_configure("head", foreground=UI_MUTED)
        self.status.tag_configure("alarm", foreground="#ff6b6b")

        self.kiosk = Kiosk(right, self.cfg.floors, self.cfg.lobby, self._select_src, self._call)
        self.kiosk.pack(anchor=tk.N)

        ttk.Label(right, text="My trips", style="Head.TLabel").pack(anchor=tk.W, pady=(6, 2))
        cols = ("trip", "car", "status", "wait", "journey", "pred")
        self.tree = ttk.Treeview(right, columns=cols, show="headings", height=5)
        for c, title, w in zip(cols, ("From → To", "Car", "Status", "Wait", "Journey", "Predicted"),
                               (80, 44, 80, 58, 66, 74)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor=tk.CENTER)
        self.tree.pack(fill=tk.X)

        ttk.Label(right, text="Building now", style="Head.TLabel").pack(anchor=tk.W, pady=(8, 2))
        self.tiles = tk.Canvas(right, height=128, bg=UI_BG, highlightthickness=0)
        self.tiles.pack(fill=tk.X)
        self.lbl_footer = ttk.Label(right, style="Muted.TLabel", wraplength=420, justify=tk.LEFT,
                                    font=("Helvetica", 9))
        self.lbl_footer.pack(anchor=tk.W, pady=(2, 8))

    # ============================================================== actions
    def reset(self) -> None:
        if self.sim is not None and self.sim.allocator is not None:
            self.sim.allocator.close()
        transport = ALLOCATORS[self.allocator_name.get()]
        if transport == "tcp" and not self.session.connected:
            self.allocator_name.set(LOCAL)
            transport = "none"
        d = self.base_cfg.dispatcher
        self.cfg = self.base_cfg.with_overrides(
            dispatcher=replace(d, algorithm=self.algorithm.get(),
                               parking=replace(d.parking, enabled=self.parking.get())),
            remote=replace(self.base_cfg.remote, host=self.session.host, port=self.session.port))
        try:
            allocator = self._make_allocator(transport)
            self.sim = Simulation(self.cfg, allocator)
        except Exception as exc:  # noqa: BLE001 - surface any allocator problem to the user
            messagebox.showerror("Allocator", f"Could not start '{self.allocator_name.get()}':\n{exc}\n\n"
                                              "Falling back to the local Python allocator.")
            self.allocator_name.set(LOCAL)
            allocator = create_allocator(self.cfg, self.algorithm.get(), "none")
            self.sim = Simulation(self.cfg, allocator)
        self.waiting = False
        self._remote_calls.clear()
        self.sim.listeners.append(self._on_event)
        self.view.attach(self.sim)
        self.my_trips.clear()
        self.kiosk.set_trip(None)
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.log.delete(0, tk.END)
        self._log(f"reset · allocator {allocator.name} · parking {'on' if self.parking.get() else 'off'}")
        self._apply_traffic()
        self._select_src(self.src_floor)
        self._redraw()

    def _make_allocator(self, transport: str):
        """The board is reached through the session's worker thread, so this never touches the network."""
        if transport == "tcp":
            check_firmware(self.session.info.device)
            return RemoteAllocator(self.cfg.settings, None, self.algorithm.get(), executor=self.session)
        return create_allocator(self.cfg, self.algorithm.get(), transport)

    def _remote(self) -> RemoteAllocator | None:
        """The asynchronous board allocator of the running simulation, if any."""
        alloc = self.sim.allocator if self.sim is not None else None
        return alloc if isinstance(alloc, RemoteAllocator) and alloc.async_mode else None

    # ============================================================== ESP32 link
    def open_connect_dialog(self) -> None:
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.lift()
            return
        self.dialog = ConnectDialog(self)

    def _allocator_chosen(self) -> None:
        if ALLOCATORS[self.allocator_name.get()] == "tcp":
            if self.session.connected:
                self.reset()
            else:
                self.allocator_name.set(LOCAL)
                self.open_connect_dialog()
            return
        self.session.disconnect()
        self.reset()

    def connect(self, host: str, port: int) -> None:
        """Connect to the board in the background; the simulation switches to it once it answers."""
        self.session.connect(host, port)

    def disconnect(self) -> None:
        self.session.disconnect()

    def _session_changed(self) -> None:
        """Runs on the Tk thread after every link state change."""
        s = self.session
        remote_active = ALLOCATORS[self.allocator_name.get()] == "tcp"
        if s.state is LinkState.CONNECTED and not remote_active:
            save_last_known(s.host, self.store)
            self.allocator_name.set(ESP32_WIFI)
            self.reset()
            self._log(f"connected to ESP32 {s.info.device} at {s.host} ({s.info.rtt_ms:.1f} ms)")
        elif s.state in (LinkState.LOST, LinkState.DISCONNECTED) and remote_active:
            self._allocator_failed(ConnectionError(s.error or "disconnected"))
        elif s.state is LinkState.DISCONNECTED and s.error:
            self._log(f"ESP32 connection failed: {s.error}")
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.refresh()

    def _allocator_failed(self, exc: Exception) -> None:
        """A call to the allocator failed: drop a dead ESP32 link and carry on locally."""
        was_remote = ALLOCATORS[self.allocator_name.get()] == "tcp"
        self.running = False
        self.btn_run.config(text="▶  Start")
        if not was_remote:
            messagebox.showerror("Simulation stopped", str(exc))
            return
        self.allocator_name.set(LOCAL)
        if self.session.state is not LinkState.LOST:
            self.session.disconnect()
        self.reset()
        if isinstance(exc, FirmwareOutdatedError):
            self._log(f"{exc} Switched to the local Python allocator")
            messagebox.showerror("Flash the board again", f"{exc}\n\nSwitched to the local Python allocator.")
            return
        self._log(f"ESP32 link lost ({exc}) - switched to the local Python allocator")
        if str(exc) != "disconnected":
            messagebox.showerror("ESP32 connection lost",
                                 f"{exc}\n\nSwitched to the local Python allocator and restarted the "
                                 "simulation. Press Connect to try the board again.")

    def _draw_link(self) -> None:
        alloc = self.sim.allocator if self.sim is not None else None
        lat = getattr(alloc, "latencies_ms", None)
        if lat and self.session.connected:
            self.session.rtt_ms = sum(lat[-20:]) / len(lat[-20:])
        level, text = self.session.summary()
        if self.waiting:
            text += "  · waiting for the board…"
        self.pill.set(level, text)
        busy = self.session.state in (LinkState.CONNECTED, LinkState.CONNECTING)
        self.btn_disconnect.state(["!disabled" if busy else "disabled"])

    # ============================================================== CSV replay
    def load_requests(self) -> None:
        path = filedialog.askopenfilename(title="Load requests.csv", filetypes=[("Requests CSV", "*.csv"),
                                                                              ("All files", "*.*")])
        if path:
            self.replay_requests(path)

    def replay_requests(self, path: str) -> bool:
        """Validate a contract requests CSV, restart the simulation and schedule every request."""
        try:
            reqs = load_replay(path, self.cfg.floors)
        except ReplayError as exc:
            messagebox.showerror("Load requests", str(exc))
            return False
        self.traffic.set(TRAFFIC_OFF)
        self.reset()
        assert self.sim is not None
        for r in reqs:
            self.sim.add_request(r)
        self._log(f"loaded {len(reqs)} requests from {path.rsplit('/', 1)[-1]} "
                  f"(t = {reqs[0].time_s:.0f}..{reqs[-1].time_s:.0f} s) - replaying")
        if not self.running:
            self.toggle_run()
        return True

    def toggle_run(self) -> None:
        self.running = not self.running
        self.btn_run.config(text="⏸  Pause" if self.running else "▶  Start")
        self._last_wall = time.perf_counter()

    def _apply_traffic(self) -> None:
        assert self.sim is not None
        self.sim.clear_pending()
        preset = self.traffic.get()
        if preset == TRAFFIC_OFF:
            return
        self._traffic_gen += 1
        cfg = with_preset(self.cfg, preset, 4 * 3600, seed=self.cfg.seed + self._traffic_gen)
        t0 = self.sim.now
        for r in RequestGenerator(cfg).generate(prefix=f"B{self._traffic_gen}-"):
            self.sim.add_request(Request(t0 + r.time_s, r.request_id, r.src, r.dst))
        self._log(f"background traffic: {preset}")
        if not self.running:
            self.toggle_run()

    def _reachable(self, src: int) -> set[int]:
        out: set[int] = set()
        for e in self.cfg.elevators:
            if e.serves(src):
                out.update(e.floors)
        out.discard(src)
        return out

    def _select_src(self, f: int) -> None:
        self.src_floor = f
        self.view.selected_floor = f
        self.kiosk.set_source(f, self._reachable(f))

    def _call(self, dst: int) -> None:
        assert self.sim is not None
        src = self.src_floor
        try:
            if self._remote() is not None:       # the board answers later: the tick loop processes the call
                req = Request(self.sim.now, self.sim.new_request_id("K"), src, dst)
                self.sim.add_request(req, interactive=True)
                self._remote_calls.add(req.request_id)
                if not self.running:
                    self.toggle_run()
                return
            p = self.sim.call_now(src, dst, interactive=True)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Call failed", str(exc))
            return
        self._trip_started(p)
        if not self.running:
            self.toggle_run()

    def _trip_started(self, p: Passenger) -> None:
        name = self.cfg.elevators[p.car_id].id
        self.my_trips.append(p)
        self.kiosk.set_trip(p, name)
        self.view.show_ticket(p.src, f"→ {p.target}   take {name}", car_color(p.car_id))
        self.tree.insert("", 0, iid=str(p.pid), values=(f"{p.src} → {p.target}", name, "waiting", "", "", ""))

    def _snapshot(self) -> None:
        from .svg_export import canvas_to_svg
        path = filedialog.asksaveasfilename(defaultextension=".svg", filetypes=[("SVG image", "*.svg")],
                                            initialfile="elevator_snapshot.svg")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(canvas_to_svg(self.view))
            self._log(f"snapshot saved: {path}")

    # ============================================================== loop
    def _tick(self) -> None:
        now_wall = time.perf_counter()
        if self.running and self.sim is not None:
            dt = min(0.25, now_wall - self._last_wall) * self.speed.get()
            try:
                self._advance(self.sim.now + dt)
            except Exception as exc:  # noqa: BLE001 - e.g. ESP32 link lost
                self._allocator_failed(exc)
        self._last_wall = now_wall
        self.ui.poll()
        self._redraw()
        self.root.after(self.cfg.simulation.gui_tick_ms, self._tick)

    def _advance(self, target: float) -> None:
        """Move the simulation to ``target``. With the board, stop at each request until its answer is back
        (virtual time is paused, so the result is the same as a blocking call), without blocking Tk."""
        sim, remote = self.sim, self._remote()
        assert sim is not None
        if remote is None:
            sim.advance_to(target)
            return
        error = remote.take_error()
        if error is not None:
            raise error
        self.waiting = False
        while sim.next_event_time() <= target:
            req = sim.next_request()
            if req is not None:
                if remote.request_state(req.request_id) == "none":
                    remote.begin_request(req)
                if remote.request_state(req.request_id) == "pending":
                    self.waiting = True
                    return
            sim.step()
        sim.advance_to(target)

    def _on_event(self, ev: SimEvent) -> None:
        p = ev.passenger
        if p is not None and ev.kind == "request" and p.request_id in self._remote_calls:
            self._remote_calls.discard(p.request_id)
            self._trip_started(p)
        name = self.cfg.elevators[ev.car_id].id if ev.car_id is not None else "?"
        if ev.kind == "alight" and p is not None:
            self.view.notify_alight(p.pid, ev.car_id, p.target)
        if p is not None and p.interactive:
            if ev.kind == "request":
                self._log(f"{ev.time:8.1f}s  YOU  {p.src}→{p.target}: take {name} "
                          f"(predicted wait {p.predicted_wait:.0f}s)")
            elif ev.kind == "board":
                self._log(f"{ev.time:8.1f}s  YOU  boarded {name} after {p.wait_time:.1f}s")
            elif ev.kind == "alight":
                self._log(f"{ev.time:8.1f}s  YOU  arrived at {p.target}: wait {p.wait_time:.1f}s, "
                          f"journey {p.journey_time:.1f}s")
        if ev.kind == "park":
            self._log(f"{ev.time:8.1f}s  {name} parks at floor {ev.floor}")
        elif ev.kind == "left" and p is not None:
            self._log(f"{ev.time:8.1f}s  {name} full - {p.request_id} calls again")

    def _log(self, text: str) -> None:
        self.log.insert(0, text)
        if self.log.size() > 300:
            self.log.delete(300, tk.END)

    # ============================================================== drawing
    def _redraw(self) -> None:
        sim = self.sim
        if sim is None:
            return
        self.lbl_speed.config(text=f"×{self.speed.get():.1f}")
        mm, ss = divmod(int(sim.now), 60)
        hh, mm = divmod(mm, 60)
        self.lbl_clock.config(text=f"sim t = {hh:02d}:{mm:02d}:{ss:02d}")
        self._draw_link()
        self.view.redraw()
        self.kiosk.update_live(sim.now)
        self._update_trips(sim)
        self._update_tiles(sim)
        self._update_status(sim)

    def _update_trips(self, sim: Simulation) -> None:
        for p in self.my_trips[-30:]:
            if not self.tree.exists(str(p.pid)):
                continue
            if p.state == PassengerState.WAITING:
                status, wait, jour = "waiting", sim.now - p.request_time, sim.now - p.request_time
            elif p.state == PassengerState.RIDING:
                status, wait, jour = "riding", p.wait_time, sim.now - p.request_time
            elif p.state == PassengerState.DELIVERED:
                status, wait, jour = "arrived ✔", p.wait_time, p.journey_time
            else:
                status, wait, jour = "re-called", sim.now - p.request_time, sim.now - p.request_time
            self.tree.item(str(p.pid), values=(f"{p.src} → {p.target}", self.cfg.elevators[p.car_id].id, status,
                                               f"{wait:.1f}", f"{jour:.1f}", f"{p.predicted_journey:.1f}"))

    def _update_tiles(self, sim: Simulation) -> None:
        c = self.tiles
        c.delete("all")
        ps = list(sim.passengers.values())
        done = [p for p in ps if p.state == PassengerState.DELIVERED]
        waiting = sum(1 for p in ps if p.state == PassengerState.WAITING)
        riding = sum(1 for p in ps if p.state == PassengerState.RIDING)
        aw = sum(p.wait_time for p in done) / len(done) if done else 0.0
        aj = sum(p.journey_time for p in done) / len(done) if done else 0.0
        mw = max((p.wait_time for p in done), default=0.0)
        snap = sim.traffic.snapshot(sim.now)
        corr = getattr(sim.allocator, "corrections", 0) if sim.allocator is not None and \
            not hasattr(sim.allocator, "stats") else "-"
        tiles = [("avg wait", f"{aw:.1f}s", UI_GOOD if aw < 20 else UI_WARN),
                 ("avg journey", f"{aj:.1f}s", UI_ACCENT),
                 ("max wait", f"{mw:.0f}s", UI_WARN if mw > 60 else UI_TEXT),
                 ("delivered", str(len(done)), UI_TEXT),
                 ("waiting / riding", f"{waiting} / {riding}", UI_TEXT),
                 ("traffic", f"{snap.rate_per_min:.1f}/min", UI_MUTED)]
        w = max(c.winfo_width(), 200)
        cols = 3 if w >= 390 else 2
        tw = (w - 4) / cols
        rows = (len(tiles) + cols - 1) // cols
        c.configure(height=rows * 62 + 2)
        for k, (title, value, col) in enumerate(tiles):
            r, q = divmod(k, cols)
            x0, y0 = q * tw + 2, r * 62 + 2
            c.create_rectangle(x0, y0, x0 + tw - 6, y0 + 56, fill=UI_CARD, outline=UI_BORDER)
            c.create_text(x0 + 10, y0 + 14, text=title.upper(), anchor="w", fill=UI_MUTED,
                          font=("Helvetica", 8, "bold"))
            c.create_text(x0 + 10, y0 + 36, text=value, anchor="w", fill=col, font=("Helvetica", 16, "bold"))
        self.lbl_footer.config(wraplength=max(w - 8, 200),
                               text=f"allocator {sim.allocator.name} · pattern {snap.pattern} · "
                                    f"twin corrections {corr}")

    def _update_status(self, sim: Simulation) -> None:
        t = self.status
        t.configure(state="normal")
        t.delete("1.0", tk.END)
        t.insert(tk.END, "car  floor  speed  load      door     next stops\n", "head")
        for e in sim.elevators:
            r = e.read_sensors(sim.now)
            stops = " ".join(str(s.floor) for s in e.plan[:5]) + (" …" if len(e.plan) > 5 else "")
            t.insert(tk.END, f"{e.name:<4} ", f"car{e.car_id}")
            t.insert(tk.END, f"{r.position_floors:5.1f}  {r.speed:4.2f}  {e.load:2d}/{e.capacity:<2d} "
                             f"{r.load_kg:4.0f}kg {r.door:8s} {stops or '-'}")
            if r.alarms:
                t.insert(tk.END, "  " + ",".join(r.alarms), "alarm")
            t.insert(tk.END, "\n")
        t.configure(state="disabled")

    def _on_close(self) -> None:
        self.session.disconnect()
        if self.sim is not None and self.sim.allocator is not None:
            self.sim.allocator.close()
        self.root.destroy()


def launch(cfg: SimulationConfig, algorithm: str | None = None, transport: str | None = None) -> None:
    root = tk.Tk()
    ElevatorApp(root, cfg, algorithm, transport)
    root.mainloop()
