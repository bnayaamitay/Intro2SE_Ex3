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
from tkinter import filedialog, messagebox, ttk

from ..config import SimulationConfig
from ..contract import Request
from ..dispatch import create_allocator
from ..generator import PRESETS, RequestGenerator, with_preset
from ..model import Passenger, PassengerState
from ..simulator import SimEvent, Simulation
from .building_view import BuildingCanvas
from .kiosk import Kiosk
from .theme import (UI_ACCENT, UI_BG, UI_BORDER, UI_CARD, UI_GOOD, UI_MUTED, UI_PANEL, UI_TEXT, UI_WARN,
                    car_color)

ALLOCATORS = {"Python twin (local)": "none", "ESP32 over WiFi": "tcp", "ESP32 host build": "subprocess"}
TRAFFIC_OFF = "off"


class ElevatorApp:
    def __init__(self, root: tk.Tk, cfg: SimulationConfig, algorithm: str | None = None,
                 transport: str | None = None):
        self.root = root
        self.base_cfg = cfg
        self.cfg = cfg
        root.title(f"Smart Elevator · destination dispatch · {cfg.building.name}")
        root.geometry("1480x940")
        root.minsize(1220, 780)
        root.configure(bg=UI_BG)

        self.running = False
        self.speed = tk.DoubleVar(value=cfg.simulation.gui_default_speed)
        self.algorithm = tk.StringVar(value=algorithm or cfg.dispatcher.algorithm)
        start = next((k for k, v in ALLOCATORS.items() if v == (transport or "none")), "Python twin (local)")
        self.allocator_name = tk.StringVar(value=start)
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
        top = ttk.Frame(self.root, style="Panel.TFrame", padding=(10, 7))
        top.pack(side=tk.TOP, fill=tk.X)
        self.btn_run = ttk.Button(top, text="▶  Start", width=10, style="Accent.TButton", command=self.toggle_run)
        self.btn_run.pack(side=tk.LEFT)
        ttk.Button(top, text="⟲ Reset", command=self.reset).pack(side=tk.LEFT, padx=6)
        ttk.Button(top, text="📷 Snapshot", command=self._snapshot).pack(side=tk.LEFT)

        def label(text):
            ttk.Label(top, text=text, style="Bar.TLabel").pack(side=tk.LEFT, padx=(16, 4))

        label("Speed")
        ttk.Scale(top, from_=0.5, to=40, variable=self.speed, length=140).pack(side=tk.LEFT)
        self.lbl_speed = ttk.Label(top, width=6, style="Panel.TLabel")
        self.lbl_speed.pack(side=tk.LEFT)
        label("Algorithm")
        cb = ttk.Combobox(top, textvariable=self.algorithm, width=11, state="readonly",
                          values=["mci", "greedy", "nearest", "round_robin"])
        cb.pack(side=tk.LEFT)
        cb.bind("<<ComboboxSelected>>", lambda e: self.reset())
        label("Allocator")
        cb2 = ttk.Combobox(top, textvariable=self.allocator_name, width=18, state="readonly",
                           values=list(ALLOCATORS))
        cb2.pack(side=tk.LEFT)
        cb2.bind("<<ComboboxSelected>>", lambda e: self.reset())
        label("Traffic")
        cb3 = ttk.Combobox(top, textvariable=self.traffic, width=10, state="readonly",
                           values=[TRAFFIC_OFF, *sorted(PRESETS)])
        cb3.pack(side=tk.LEFT)
        cb3.bind("<<ComboboxSelected>>", lambda e: self._apply_traffic())
        ttk.Checkbutton(top, text="Smart parking", variable=self.parking, command=self.reset).pack(side=tk.LEFT,
                                                                                                  padx=12)
        self.lbl_clock = ttk.Label(top, style="Panel.TLabel", font=("Menlo", 12, "bold"))
        self.lbl_clock.pack(side=tk.RIGHT)

        body = ttk.Frame(self.root)
        body.pack(fill=tk.BOTH, expand=True)
        right = ttk.Frame(body, padding=(8, 8, 10, 8), width=450)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        left = ttk.Frame(body, padding=(10, 8, 0, 8))
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.view = BuildingCanvas(left, on_floor_click=self._select_src)
        self.view.pack(fill=tk.BOTH, expand=True)
        bottom = ttk.Frame(left)
        bottom.pack(fill=tk.X, pady=(6, 0))
        self.log = tk.Listbox(bottom, height=7, font=("Menlo", 10), bg=UI_CARD, fg=UI_TEXT, borderwidth=0,
                              highlightthickness=0, selectbackground="#1c4f7c", activestyle="none")
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.status = tk.Text(bottom, height=7, width=58, font=("Menlo", 10), bg=UI_CARD, fg=UI_TEXT,
                              borderwidth=0, highlightthickness=0, state="disabled")
        self.status.pack(side=tk.LEFT, fill=tk.Y, padx=(6, 0))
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

    # ============================================================== actions
    def reset(self) -> None:
        if self.sim is not None and self.sim.allocator is not None:
            self.sim.allocator.close()
        transport = ALLOCATORS[self.allocator_name.get()]
        d = self.base_cfg.dispatcher
        self.cfg = self.base_cfg.with_overrides(
            dispatcher=replace(d, algorithm=self.algorithm.get(),
                               parking=replace(d.parking, enabled=self.parking.get())))
        try:
            allocator = create_allocator(self.cfg, self.algorithm.get(), transport)
            self.sim = Simulation(self.cfg, allocator)
        except Exception as exc:  # noqa: BLE001 - surface any connection problem to the user
            messagebox.showerror("Allocator", f"Could not start '{self.allocator_name.get()}':\n{exc}\n\n"
                                              "Falling back to the local Python allocator.")
            self.allocator_name.set("Python twin (local)")
            allocator = create_allocator(self.cfg, self.algorithm.get(), "none")
            self.sim = Simulation(self.cfg, allocator)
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
            p = self.sim.call_now(src, dst, interactive=True)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Call failed", str(exc))
            return
        name = self.cfg.elevators[p.car_id].id
        self.my_trips.append(p)
        self.kiosk.set_trip(p, name)
        self.view.show_ticket(src, f"→ {dst}   take {name}", car_color(p.car_id))
        self.tree.insert("", 0, iid=str(p.pid), values=(f"{src} → {dst}", name, "waiting", "", "", ""))
        if not self.running:
            self.toggle_run()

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
                self.sim.advance_to(self.sim.now + dt)
            except Exception as exc:  # noqa: BLE001 - e.g. ESP32 link lost
                self.running = False
                self.btn_run.config(text="▶  Start")
                messagebox.showerror("Simulation stopped", str(exc))
        self._last_wall = now_wall
        self._redraw()
        self.root.after(self.cfg.simulation.gui_tick_ms, self._tick)

    def _on_event(self, ev: SimEvent) -> None:
        p = ev.passenger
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
        w = max(c.winfo_width(), 420)
        tw = (w - 8) / 3
        for k, (title, value, col) in enumerate(tiles):
            r, q = divmod(k, 3)
            x0, y0 = q * tw + 2, r * 62 + 2
            c.create_rectangle(x0, y0, x0 + tw - 6, y0 + 56, fill=UI_CARD, outline=UI_BORDER)
            c.create_text(x0 + 10, y0 + 14, text=title.upper(), anchor="w", fill=UI_MUTED,
                          font=("Helvetica", 8, "bold"))
            c.create_text(x0 + 10, y0 + 36, text=value, anchor="w", fill=col, font=("Helvetica", 16, "bold"))
        c.create_text(w - 6, 126, anchor="se", fill=UI_MUTED, font=("Helvetica", 8),
                      text=f"allocator {sim.allocator.name} · pattern {snap.pattern} · twin corrections {corr}")

    def _update_status(self, sim: Simulation) -> None:
        t = self.status
        t.configure(state="normal")
        t.delete("1.0", tk.END)
        t.insert(tk.END, "car  floor  speed  load      door     next stops\n", "head")
        for e in sim.elevators:
            r = e.read_sensors(sim.now)
            stops = " ".join(str(s.floor) for s in e.plan[:6]) + (" …" if len(e.plan) > 6 else "")
            t.insert(tk.END, f"{e.name:<4} ", f"car{e.car_id}")
            t.insert(tk.END, f"{r.position_floors:5.1f}  {r.speed:4.2f}  {e.load:2d}/{e.capacity:<2d} "
                             f"{r.load_kg:4.0f}kg {r.door:8s} {stops or '-'}")
            if r.alarms:
                t.insert(tk.END, "  " + ",".join(r.alarms), "alarm")
            t.insert(tk.END, "\n")
        t.configure(state="disabled")

    def _on_close(self) -> None:
        if self.sim is not None and self.sim.allocator is not None:
            self.sim.allocator.close()
        self.root.destroy()


def launch(cfg: SimulationConfig, algorithm: str | None = None, transport: str | None = None) -> None:
    root = tk.Tk()
    ElevatorApp(root, cfg, algorithm, transport)
    root.mainloop()
