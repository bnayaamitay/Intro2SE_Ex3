"""Interactive Tk GUI.

Left:   the building - shafts with animated cars (doors, load, planned stops) and the
        passengers waiting on every floor, coloured by the car they were assigned to.
Right:  a destination-dispatch kiosk - pick the floor you stand on, press the floor
        you want to go to, and the system tells you which car to take.  Your trips are
        tracked live (wait, journey, prediction).  Below: statistics, cabin sensor
        telemetry and controls (speed, algorithm, background traffic, ESP32 link).
"""

from __future__ import annotations

import time
import tkinter as tk
from dataclasses import replace
from tkinter import messagebox, ttk

from ..config import SimulationConfig
from ..dispatch import create_dispatcher
from ..generator import PRESETS, RequestGenerator, with_preset
from ..model import CarPhase, Passenger, PassengerState, car_letter
from ..simulator import SimEvent, Simulation

CAR_COLORS = ["#2b7bd6", "#e8833a", "#2ea05a", "#9b59b6", "#d64545", "#16a2a2", "#b8860b", "#7f8c8d",
              "#c0392b", "#27ae60", "#8e44ad", "#2980b9", "#d35400", "#1abc9c", "#f39c12", "#34495e"]
PHASE_FILL = {CarPhase.IDLE: "#dfe6ee", CarPhase.MOVING: "#ffffff", CarPhase.DOOR_OPENING: "#fff4c2",
              CarPhase.DWELL: "#ffe58a", CarPhase.DOOR_CLOSING: "#fff4c2"}
ALLOCATORS = {"Python (local)": "none", "ESP32 over WiFi": "tcp", "ESP32 host build": "subprocess"}
TRAFFIC_OFF = "off"


class ElevatorApp:
    def __init__(self, root: tk.Tk, cfg: SimulationConfig):
        self.root = root
        self.base_cfg = cfg
        self.cfg = cfg
        root.title(f"Smart Elevator - destination dispatch ({cfg.building.name})")
        root.geometry("1440x920")
        root.minsize(1200, 760)

        self.running = False
        self.speed = tk.DoubleVar(value=cfg.simulation.gui_default_speed)
        self.algorithm = tk.StringVar(value=cfg.dispatcher.algorithm)
        self.allocator = tk.StringVar(value="Python (local)")
        self.traffic = tk.StringVar(value=TRAFFIC_OFF)
        self.parking = tk.BooleanVar(value=cfg.dispatcher.parking.enabled)
        self.src_floor = tk.IntVar(value=cfg.building.lobby_floor)
        self.my_trips: list[Passenger] = []
        self.sim: Simulation | None = None
        self._last_wall = time.perf_counter()

        self._build_layout()
        self.reset()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(self.cfg.simulation.gui_tick_ms, self._tick)

    # ================================================================ layout
    def _build_layout(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Big.TLabel", font=("Helvetica", 22, "bold"))
        style.configure("Head.TLabel", font=("Helvetica", 13, "bold"))
        style.configure("Floor.TButton", width=3, padding=(2, 4))
        style.configure("Sel.TButton", width=3, padding=(2, 4), foreground="#c0392b")

        top = ttk.Frame(self.root, padding=(8, 6))
        top.pack(side=tk.TOP, fill=tk.X)
        self.btn_run = ttk.Button(top, text="▶ Start", width=10, command=self.toggle_run)
        self.btn_run.pack(side=tk.LEFT)
        ttk.Button(top, text="⟲ Reset", command=self.reset).pack(side=tk.LEFT, padx=4)
        ttk.Label(top, text="Speed").pack(side=tk.LEFT, padx=(14, 2))
        ttk.Scale(top, from_=0.5, to=40, variable=self.speed, length=150).pack(side=tk.LEFT)
        self.lbl_speed = ttk.Label(top, width=6)
        self.lbl_speed.pack(side=tk.LEFT)
        ttk.Label(top, text="Algorithm").pack(side=tk.LEFT, padx=(14, 2))
        cb = ttk.Combobox(top, textvariable=self.algorithm, width=12, state="readonly",
                          values=["mci", "greedy", "nearest", "round_robin"])
        cb.pack(side=tk.LEFT)
        cb.bind("<<ComboboxSelected>>", lambda e: self.reset())
        ttk.Label(top, text="Allocator").pack(side=tk.LEFT, padx=(14, 2))
        cb2 = ttk.Combobox(top, textvariable=self.allocator, width=17, state="readonly",
                           values=list(ALLOCATORS))
        cb2.pack(side=tk.LEFT)
        cb2.bind("<<ComboboxSelected>>", lambda e: self.reset())
        ttk.Label(top, text="Background traffic").pack(side=tk.LEFT, padx=(14, 2))
        cb3 = ttk.Combobox(top, textvariable=self.traffic, width=11, state="readonly",
                           values=[TRAFFIC_OFF, *sorted(PRESETS)])
        cb3.pack(side=tk.LEFT)
        cb3.bind("<<ComboboxSelected>>", lambda e: self._apply_traffic())
        ttk.Checkbutton(top, text="Smart parking", variable=self.parking,
                        command=self.reset).pack(side=tk.LEFT, padx=10)
        self.lbl_clock = ttk.Label(top, style="Head.TLabel")
        self.lbl_clock.pack(side=tk.RIGHT)

        body = ttk.Frame(self.root)
        body.pack(fill=tk.BOTH, expand=True)
        right = ttk.Frame(body, padding=8, width=440)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        left = ttk.Frame(body, padding=(8, 0, 0, 8))
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(left, bg="#f7f9fb", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        log_frame = ttk.Frame(left)
        log_frame.pack(fill=tk.X)
        self.log = tk.Listbox(log_frame, height=6, font=("Menlo", 10))
        self.log.pack(fill=tk.X)

        self._build_kiosk(right)

    def _build_kiosk(self, parent: ttk.Frame) -> None:
        n = self.cfg.num_floors
        ttk.Label(parent, text="Destination kiosk", style="Head.TLabel").pack(anchor=tk.W)
        ttk.Label(parent, text="1. The floor you are on:").pack(anchor=tk.W, pady=(6, 0))
        self.src_buttons = self._floor_grid(parent, n, self._select_src)
        ttk.Label(parent, text="2. Press your destination to call:").pack(anchor=tk.W, pady=(8, 0))
        self.dst_buttons = self._floor_grid(parent, n, self._call)

        disp = tk.Frame(parent, bg="#101820", padx=10, pady=8)
        disp.pack(fill=tk.X, pady=8)
        self.lbl_assign = tk.Label(disp, text="Choose a destination", fg="#7CFC00", bg="#101820",
                                   font=("Helvetica", 17, "bold"))
        self.lbl_assign.pack(anchor=tk.W)
        self.lbl_assign2 = tk.Label(disp, text="", fg="#d0d8e0", bg="#101820", font=("Helvetica", 11))
        self.lbl_assign2.pack(anchor=tk.W)

        ttk.Label(parent, text="My trips", style="Head.TLabel").pack(anchor=tk.W)
        cols = ("trip", "car", "status", "wait", "journey", "pred")
        self.tree = ttk.Treeview(parent, columns=cols, show="headings", height=7)
        for c, title, w in zip(cols, ("From → To", "Car", "Status", "Wait s", "Journey s", "Predicted s"),
                               (78, 36, 74, 60, 70, 76)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor=tk.CENTER)
        self.tree.pack(fill=tk.X)
        self.lbl_mine = ttk.Label(parent, text="")
        self.lbl_mine.pack(anchor=tk.W, pady=(2, 6))

        ttk.Label(parent, text="Building statistics", style="Head.TLabel").pack(anchor=tk.W)
        self.lbl_stats = ttk.Label(parent, text="", justify=tk.LEFT, font=("Menlo", 10))
        self.lbl_stats.pack(anchor=tk.W)
        ttk.Label(parent, text="Cabin sensors", style="Head.TLabel").pack(anchor=tk.W, pady=(6, 0))
        self.lbl_sensors = ttk.Label(parent, text="", justify=tk.LEFT, font=("Menlo", 10))
        self.lbl_sensors.pack(anchor=tk.W)

    def _floor_grid(self, parent, n: int, command) -> list[ttk.Button]:
        frame = ttk.Frame(parent)
        frame.pack(anchor=tk.W)
        cols = 10 if n > 10 else n
        buttons = []
        for f in range(n):
            b = ttk.Button(frame, text=str(f), style="Floor.TButton", command=lambda f=f: command(f))
            r = (n - 1 - f) // cols if n > cols else 0  # highest floors on top
            b.grid(row=r, column=f % cols, padx=1, pady=1)
            buttons.append(b)
        return buttons

    # ============================================================== actions
    def reset(self) -> None:
        if self.sim is not None:
            self.sim.dispatcher.close()
        transport = ALLOCATORS[self.allocator.get()]
        self.cfg = self.base_cfg.with_overrides(
            dispatcher=replace(self.base_cfg.dispatcher, algorithm=self.algorithm.get()))
        try:
            dispatcher = create_dispatcher(self.cfg, self.algorithm.get(), transport, self.parking.get())
        except Exception as exc:  # noqa: BLE001 - surface any connection problem to the user
            messagebox.showerror("Allocator", f"Could not start '{self.allocator.get()}':\n{exc}\n\n"
                                              "Falling back to the local Python allocator.")
            self.allocator.set("Python (local)")
            dispatcher = create_dispatcher(self.cfg, self.algorithm.get(), "none", self.parking.get())
        self.sim = Simulation(self.cfg, dispatcher)
        self.sim.listeners.append(self._on_event)
        self.my_trips.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.log.delete(0, tk.END)
        self._log(f"reset: algorithm={dispatcher.name}, parking={'on' if self.parking.get() else 'off'}")
        self.lbl_assign.config(text="Choose a destination")
        self.lbl_assign2.config(text="")
        self._apply_traffic()
        self._select_src(self.src_floor.get())
        self._redraw()

    def toggle_run(self) -> None:
        self.running = not self.running
        self.btn_run.config(text="⏸ Pause" if self.running else "▶ Start")
        self._last_wall = time.perf_counter()

    def _apply_traffic(self) -> None:
        assert self.sim is not None
        self.sim.clear_pending()
        preset = self.traffic.get()
        if preset == TRAFFIC_OFF:
            return
        cfg = with_preset(self.cfg, preset, 4 * 3600, seed=int(self.sim.now) + 1)
        t0 = self.sim.now
        for r in RequestGenerator(cfg).generate():
            self.sim.add_request(t0 + r.time, r.src, r.target)
        self._log(f"background traffic: {preset}")

    def _select_src(self, f: int) -> None:
        self.src_floor.set(f)
        for i, b in enumerate(self.src_buttons):
            b.configure(style="Sel.TButton" if i == f else "Floor.TButton")
        for i, b in enumerate(self.dst_buttons):
            b.state(["disabled"] if i == f else ["!disabled"])

    def _call(self, dst: int) -> None:
        assert self.sim is not None
        src = self.src_floor.get()
        if src == dst:
            return
        try:
            p = self.sim.call_now(src, dst, interactive=True)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Call failed", str(exc))
            return
        self.my_trips.append(p)
        letter = car_letter(p.car_id)
        self.lbl_assign.config(text=f"Floor {src} → {dst}:  go to elevator {letter}",
                               fg=CAR_COLORS[p.car_id % len(CAR_COLORS)])
        self.lbl_assign2.config(text=f"predicted wait {p.predicted_wait:.1f}s · "
                                     f"arrival in {p.predicted_journey:.1f}s")
        self.tree.insert("", tk.END, iid=str(p.pid), values=(f"{src} → {dst}", letter, "waiting", "", "", ""))
        if not self.running:
            self.toggle_run()

    # ============================================================== loop
    def _tick(self) -> None:
        now_wall = time.perf_counter()
        if self.running and self.sim is not None:
            dt = (now_wall - self._last_wall) * self.speed.get()
            try:
                self.sim.advance_to(self.sim.now + dt)
            except Exception as exc:  # noqa: BLE001 - e.g. ESP32 link lost
                self.running = False
                self.btn_run.config(text="▶ Start")
                messagebox.showerror("Simulation stopped", str(exc))
        self._last_wall = now_wall
        self._redraw()
        self.root.after(self.cfg.simulation.gui_tick_ms, self._tick)

    def _on_event(self, ev: SimEvent) -> None:
        p = ev.passenger
        if ev.kind == "request" and p is not None:
            if p.interactive:
                self._log(f"{ev.time:8.1f}s  YOU  {p.src}→{p.target} assigned car {car_letter(p.car_id)}")
        elif ev.kind == "alight" and p is not None and p.interactive:
            self._log(f"{ev.time:8.1f}s  YOU  arrived at {p.target}: wait {p.wait_time:.1f}s, "
                      f"journey {p.journey_time:.1f}s")
        elif ev.kind == "board" and p is not None and p.interactive:
            self._log(f"{ev.time:8.1f}s  YOU  boarded car {car_letter(ev.car_id)} after {p.wait_time:.1f}s")
        elif ev.kind == "park":
            self._log(f"{ev.time:8.1f}s  car {car_letter(ev.car_id)} parks at floor {ev.floor}")

    def _log(self, text: str) -> None:
        self.log.insert(0, text)
        if self.log.size() > 300:
            self.log.delete(300, tk.END)

    # ============================================================== drawing
    def _redraw(self) -> None:
        sim = self.sim
        if sim is None:
            return
        self.lbl_speed.config(text=f"x{self.speed.get():.1f}")
        mm, ss = divmod(int(sim.now), 60)
        hh, mm = divmod(mm, 60)
        self.lbl_clock.config(text=f"t = {hh:02d}:{mm:02d}:{ss:02d}")
        self._draw_building(sim)
        self._update_trips(sim)
        self._update_stats(sim)

    def _draw_building(self, sim: Simulation) -> None:
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 600), max(c.winfo_height(), 400)
        n, cars = self.cfg.num_floors, sim.elevators
        top, bottom = 24, 10
        row = (h - top - bottom) / n
        x_label, x_wait, wait_w = 8, 46, 190
        x_shaft0 = x_wait + wait_w + 10
        shaft_w = min(110, (w - x_shaft0 - 10) / len(cars))

        def y_of(floor: float) -> float:
            return top + (n - 1 - floor) * row

        for i, car in enumerate(cars):
            x = x_shaft0 + i * shaft_w
            c.create_text(x + shaft_w / 2, 12, text=f"Elevator {car_letter(i)}",
                          fill=CAR_COLORS[i % len(CAR_COLORS)], font=("Helvetica", 11, "bold"))
            c.create_rectangle(x + 6, top, x + shaft_w - 6, top + n * row, fill="#e9eef3", outline="#c5cfd9")
        waiting: dict[int, list[Passenger]] = {}
        for p in sim.passengers.values():
            if p.state == PassengerState.WAITING:
                waiting.setdefault(p.src, []).append(p)
        sel = self.src_floor.get()
        for f in range(n):
            y = y_of(f)
            if f == sel:
                c.create_rectangle(0, y, x_shaft0 - 4, y + row, fill="#fdeaea", outline="")
            c.create_line(0, y + row, w, y + row, fill="#d5dde5")
            c.create_text(x_label + 16, y + row / 2, text=str(f), font=("Helvetica", 11, "bold"),
                          fill="#c0392b" if f == sel else "#34495e")
            ps = waiting.get(f, [])
            for k, p in enumerate(ps[:12]):
                cx = x_wait + 8 + k * 15
                cy = y + row / 2
                col = CAR_COLORS[p.car_id % len(CAR_COLORS)] if p.car_id is not None else "#888"
                r = 6 if p.interactive else 5
                c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=col,
                              outline="#000" if p.interactive else "", width=2 if p.interactive else 1)
            if len(ps) > 12:
                c.create_text(x_wait + 8 + 12 * 15, y + row / 2, text=f"+{len(ps) - 12}", anchor=tk.W)

        for i, car in enumerate(cars):
            col = CAR_COLORS[i % len(CAR_COLORS)]
            x = x_shaft0 + i * shaft_w
            for s in car.plan:      # planned stops
                ys = y_of(s.floor) + row / 2
                c.create_line(x + 8, ys, x + 18, ys, fill=col, width=3)
            if car.park_target is not None:
                yp = y_of(car.park_target) + row / 2
                c.create_text(x + shaft_w - 14, yp, text="P", fill=col, font=("Helvetica", 9, "bold"))
            fpos = car.display_floor(sim.now)
            y = y_of(fpos)
            x0, x1 = x + 12, x + shaft_w - 12
            y0, y1 = y + 2, y + row - 2
            c.create_rectangle(x0, y0, x1, y1, fill=PHASE_FILL[car.phase], outline=col, width=3)
            opening = self._door_fraction(car, sim.now)
            gap = (x1 - x0) * 0.5 * opening
            mid = (x0 + x1) / 2
            c.create_rectangle(x0 + 2, y0 + 2, mid - gap, y1 - 2, fill="#b0bcc8", outline="")
            c.create_rectangle(mid + gap, y0 + 2, x1 - 2, y1 - 2, fill="#b0bcc8", outline="")
            mine = any(p.interactive for p in car.onboard.values())
            label = f"{car.load}/{car.capacity}" + (" ★" if mine else "")
            c.create_text(mid, (y0 + y1) / 2, text=label, font=("Helvetica", 10, "bold"), fill="#1b2631")
            arrow = "▲" if car.phase == CarPhase.MOVING and car.position(sim.now)[1] > 0 else (
                "▼" if car.phase == CarPhase.MOVING else "")
            if arrow:
                c.create_text(x1 + 6, (y0 + y1) / 2, text=arrow, fill=col, font=("Helvetica", 9))

    @staticmethod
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

    def _update_trips(self, sim: Simulation) -> None:
        done = []
        for p in self.my_trips:
            if p.state == PassengerState.WAITING:
                status, wait, jour = "waiting", sim.now - p.request_time, sim.now - p.request_time
            elif p.state == PassengerState.RIDING:
                status, wait, jour = "riding", p.wait_time, sim.now - p.request_time
            else:
                status, wait, jour = "arrived ✔", p.wait_time, p.journey_time
                done.append(p)
            self.tree.item(str(p.pid), values=(f"{p.src} → {p.target}", car_letter(p.car_id), status,
                                               f"{wait:.1f}", f"{jour:.1f}", f"{p.predicted_journey:.1f}"))
        if done:
            aw = sum(p.wait_time for p in done) / len(done)
            aj = sum(p.journey_time for p in done) / len(done)
            self.lbl_mine.config(text=f"Your completed trips: {len(done)} · avg wait {aw:.1f}s · "
                                      f"avg journey {aj:.1f}s")
        else:
            self.lbl_mine.config(text="")

    def _update_stats(self, sim: Simulation) -> None:
        ps = list(sim.passengers.values())
        done = [p for p in ps if p.state == PassengerState.DELIVERED]
        waiting = sum(1 for p in ps if p.state == PassengerState.WAITING)
        riding = sum(1 for p in ps if p.state == PassengerState.RIDING)
        if done:
            aw = sum(p.wait_time for p in done) / len(done)
            aj = sum(p.journey_time for p in done) / len(done)
            mw = max(p.wait_time for p in done)
        else:
            aw = aj = mw = 0.0
        snap = sim.dispatcher.traffic.snapshot(sim.now)
        self.lbl_stats.config(text=(
            f"requests {len(ps):5d}   delivered {len(done):5d}\n"
            f"waiting  {waiting:5d}   riding    {riding:5d}\n"
            f"avg wait {aw:6.1f}s  max wait {mw:6.1f}s\n"
            f"avg journey {aj:6.1f}s\n"
            f"traffic: {snap.pattern} ({snap.rate_per_min:.1f} calls/min)\n"
            f"allocator: {sim.dispatcher.name}"))
        lines = ["car floor  m/s   load kg  door     alarms"]
        for car in sim.elevators:
            r = car.read_sensors(sim.now)
            lines.append(f" {car_letter(car.car_id)}  {r.floor_estimate:4d} {r.speed_mps:5.2f} "
                         f"{r.load_kg:7.0f}  {r.door:8s} {','.join(r.alarms) or '-'}")
        self.lbl_sensors.config(text="\n".join(lines))

    def _on_close(self) -> None:
        if self.sim is not None:
            self.sim.dispatcher.close()
        self.root.destroy()


def launch(cfg: SimulationConfig) -> None:
    root = tk.Tk()
    ElevatorApp(root, cfg)
    root.mainloop()
