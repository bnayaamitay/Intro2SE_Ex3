"""The simulation behind the web page: commands in, snapshots and events out (no HTTP, no Tk).

Every method runs on the engine thread. The page only draws what ``snapshot`` returns; all
decisions and movements come from the Python simulator (or the board it talks to).
"""

from __future__ import annotations

import logging
import math
import secrets
import tempfile
from dataclasses import replace
from pathlib import Path

from ..board.discovery import AP_HOST
from ..board.session import BoardSession, LinkState
from ..config import ALGORITHMS, ROOT, SimulationConfig
from ..contract import ContractConfig, Request
from ..dispatch import create_allocator
from ..dispatch.allocator import Allocator, Decision
from ..dispatch.remote import FirmwareOutdatedError, RemoteAllocator, check_firmware
from ..generator import PRESETS, RequestGenerator, with_preset
from ..io_formats import write_output
from ..model import CarPhase, Passenger, PassengerState
from ..simulator import SimEvent, Simulation
from .advance import advance
from .csvload import CsvError, parse_csv

log = logging.getLogger(__name__)

SOURCES = {"python": "none", "host": "subprocess", "esp32": "tcp"}
SOURCE_NAMES = {"python": "Python twin", "host": "Host C++ build", "esp32": "ESP32 board"}
SAMPLES = {"morning": "data/samples/morning.csv", "lunch": "data/samples/lunch.csv",
           "evening": "data/samples/evening.csv", "example": "data/requests.csv"}
TRAFFIC_OFF = "off"
MIN_SPEED, MAX_SPEED = 0.5, 40.0
MAX_TICK_S = 0.25
MAX_PREVIEWS = 8
PREVIEW_ROWS = 10


class SimController:
    """Owns the ``Simulation`` shown in the browser and everything the user can change about it."""

    def __init__(self, cfg: SimulationConfig, session: BoardSession | None = None,
                 algorithm: str | None = None, transport: str | None = None, explain: bool = True) -> None:
        self.base_cfg = self.cfg = cfg
        self.session = session
        self.explain = explain
        self.algorithm = algorithm or cfg.dispatcher.algorithm
        self.source = "host" if (transport or cfg.remote.transport) == "subprocess" else "python"
        self.speed = cfg.simulation.gui_default_speed
        self.parking = cfg.dispatcher.parking.enabled
        self.traffic = TRAFFIC_OFF
        self.pause_on_decision = False
        self.running = self.waiting = False
        self.down = False                        # the board decides but its link is gone: paused
        self.prefer_board = transport == "tcp"   # started for the board: use it as soon as it answers
        self.board_ssid = ""
        self.message = ""
        self.sim: Simulation | None = None
        self._file: tuple[str, list[Request]] | None = None
        self._previews: dict[str, tuple[str, list[Request]]] = {}
        self._events: list[tuple[str, dict]] = []
        self._traffic_runs = 0
        self._stepping = self._decided = False
        if session is not None:
            session.add_listener(self._link_changed)
        self.reset()

    # ------------------------------------------------------------ set-up
    def reset(self) -> None:
        """Start again at time zero, replaying the loaded file if there is one."""
        self.close()
        if self.down or (self.source == "esp32" and not self.session.connected):
            self.source, self.down = "python", False
        d = self.base_cfg.dispatcher
        self.cfg = self.base_cfg.with_overrides(dispatcher=replace(
            d, algorithm=self.algorithm, parking=replace(d.parking, enabled=self.parking)))
        try:
            self.sim = self._new_simulation()
        except Exception as exc:  # noqa: BLE001 - any allocator problem is shown to the user
            reason = str(exc).rstrip(".")
            self.message = f"{SOURCE_NAMES[self.source]} is not available: {reason}. Using the Python twin."
            self.source = "python"
            self.sim = self._new_simulation()
        self.sim.listeners.append(self._on_sim_event)
        self._active: dict[int, Passenger] = {}
        self._totals = {"delivered": 0, "wait": 0.0, "journey": 0.0, "wait_max": 0.0, "boarded": 0}
        self._stepping = self._decided = self.waiting = False
        if self._file is not None:
            for request in self._file[1]:
                self.sim.add_request(request)
        self._schedule_traffic()
        self._events.append(("reset", {}))

    def _new_simulation(self) -> Simulation:
        if self.source == "esp32":
            allocator = self._board_allocator()
            allocator.history = []
        else:
            allocator = create_allocator(self.cfg, self.algorithm, SOURCES[self.source])
        if self.explain:
            allocator.decision_sink = self._on_decision
        return Simulation(self.cfg, allocator)

    def _board_allocator(self) -> RemoteAllocator:
        check_firmware(self.session.info.device)
        return RemoteAllocator(self.cfg.settings, None, self.algorithm, executor=self.session)

    def close(self) -> None:
        """Release the allocator (a host build process, if any)."""
        if self.sim is not None and self.sim.allocator is not None:
            self.sim.allocator.close()

    def _schedule_traffic(self) -> None:
        if self.traffic == TRAFFIC_OFF:
            return
        self._traffic_runs += 1
        cfg = with_preset(self.cfg, self.traffic, 4 * 3600, seed=self.cfg.seed + self._traffic_runs)
        start = self.sim.now
        for r in RequestGenerator(cfg).generate(prefix=f"B{self._traffic_runs}-"):
            self.sim.add_request(Request(start + r.time_s, r.request_id, r.src, r.dst))

    def allocators(self) -> list[str]:
        """Decision sources that can be picked right now."""
        native = Path(self.cfg.remote.native_binary)
        native = native if native.is_absolute() else ROOT / native
        found = ["python"] + (["host"] if native.exists() else [])
        board = self.source == "esp32" or (self.session is not None and self.session.connected)
        return found + (["esp32"] if board else [])

    # ------------------------------------------------------------ commands
    def command(self, op: str, value: object = None) -> None:
        """Apply one user action; ``ValueError`` explains a rejected one."""
        handler = getattr(self, f"_do_{op}", None)
        if handler is None:
            raise ValueError(f"unknown command {op!r}")
        self.message = ""
        handler(value)

    def _require_link(self) -> None:
        if self.down:
            raise ValueError("The board link is down: reconnect, or continue with Python.")

    def _do_start(self, _value: object) -> None:
        self._require_link()
        if self._file is not None and self._finished():
            self.reset()
        self.running = True

    def _do_pause(self, _value: object) -> None:
        self.running = self._stepping = False

    def _do_step(self, _value: object) -> None:
        self._require_link()
        self.running = self._stepping = True

    def _do_reset(self, _value: object) -> None:
        self.running = False
        self.reset()

    def _do_clear(self, _value: object) -> None:
        self._file, self.traffic, self.running = None, TRAFFIC_OFF, False
        self.reset()

    def _do_speed(self, value: object) -> None:
        speed = float(value)  # type: ignore[arg-type]
        if not math.isfinite(speed):
            raise ValueError("speed must be a number")
        self.speed = min(MAX_SPEED, max(MIN_SPEED, speed))

    def _do_algorithm(self, value: object) -> None:
        if value not in ALGORITHMS:
            raise ValueError(f"unknown algorithm {value!r}")
        self.algorithm = str(value)
        self.reset()

    def _do_allocator(self, value: object) -> None:
        if self.down and value == "python":
            self._do_continue_python(None)
            return
        if value == "esp32":
            self._require_link()
        if value not in self.allocators():
            raise ValueError(f"{value!r} is not available")
        self.source = str(value)
        self.reset()

    def _do_parking(self, value: object) -> None:
        self.parking = bool(value)
        self.reset()

    def _do_traffic(self, value: object) -> None:
        if value != TRAFFIC_OFF and value not in PRESETS:
            raise ValueError(f"unknown traffic preset {value!r}")
        self.traffic = str(value)
        if self._file is not None:           # background traffic replaces the replayed file
            self._file = None
            self.reset()
        else:
            self.sim.clear_pending()
            self._schedule_traffic()
        if self.traffic != TRAFFIC_OFF:
            self.running = True

    def _do_pause_on_decision(self, value: object) -> None:
        self.pause_on_decision = bool(value)

    def _do_continue_python(self, _value: object) -> None:
        """Carry on the paused run with a Python twin that heard everything the board heard."""
        if not self.down:
            raise ValueError("the board link is not down")
        self._continue_python()
        self.session.disconnect()               # the lost link is given up: the pill shows Python again
        self.message = "The Python twin continues from where the board stopped. Press play."

    def _continue_python(self) -> None:
        twin = create_allocator(self.cfg, self.algorithm, SOURCES["python"])
        self._replay(twin, self.sim.allocator.history)
        self._adopt(twin)
        self.source, self.down = "python", False

    @staticmethod
    def _replay(twin: Allocator, history: list) -> None:
        for message in history:
            if isinstance(message, ContractConfig):
                twin.configure(message)
            elif isinstance(message, Request):
                twin.on_request(message)
            else:
                twin.on_state(message)

    def _adopt(self, allocator: Allocator) -> None:
        if self.explain:
            allocator.decision_sink = self._on_decision
        self.sim.allocator = allocator

    def _do_call(self, value: object) -> None:
        self._require_link()
        if not isinstance(value, dict) or not {"src", "dst"} <= set(value):
            raise ValueError("a call needs src and dst")
        src, dst = int(value["src"]), int(value["dst"])
        if src == dst or src not in self.cfg.floors or dst not in self.cfg.floors:
            raise ValueError("pick two different floors of this building")
        if not self.cfg.building.can_serve(src, dst):
            raise ValueError(f"no elevator serves both {src} and {dst}")
        if self.source == "esp32":           # the board answers later: the tick loop processes the call
            self.sim.add_request(Request(self.sim.now, self.sim.new_request_id("K"), src, dst), interactive=True)
        else:
            self.sim.call_now(src, dst)
        self.running = not (self.pause_on_decision and self.source != "esp32")

    # ------------------------------------------------------------ CSV files
    def preview(self, name: str, text: str) -> dict:
        """Validate a file; a valid one gets an id that ``run`` accepts."""
        try:
            requests = parse_csv(text, self.cfg.building)
        except CsvError as exc:
            return {"name": name, "error": str(exc), "line": exc.line, "hint": exc.hint}
        preview_id = secrets.token_hex(8)
        self._previews[preview_id] = (name, requests)
        while len(self._previews) > MAX_PREVIEWS:
            del self._previews[next(iter(self._previews))]
        return {"id": preview_id, "name": name, "count": len(requests), "t0": requests[0].time_s,
                "t1": requests[-1].time_s, "rows": [r.to_dict() for r in requests[:PREVIEW_ROWS]]}

    def preview_sample(self, sample: str) -> dict:
        """Preview one of the request files shipped with the project."""
        if sample not in SAMPLES:
            raise ValueError(f"unknown sample {sample!r}")
        path = ROOT / SAMPLES[sample]
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"cannot read the sample: {exc}") from exc
        return self.preview(path.name, text)

    def run(self, preview_id: str) -> None:
        """Replay a previewed file from time zero."""
        if preview_id not in self._previews:
            raise ValueError("this preview has expired: load the file again")
        name, requests = self._previews[preview_id]
        self.load(requests, name)
        self.running = True

    def load(self, requests: list[Request], name: str = "requests.csv") -> None:
        """Schedule ``requests`` on a fresh simulation."""
        self._file, self.traffic, self.message = (name, list(requests)), TRAFFIC_OFF, ""
        self.reset()

    def output_csv(self) -> bytes:
        """The contract ``output.csv`` of the run so far."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "output.csv"
            write_output(path, self.sim.result())
            return path.read_bytes()

    # ------------------------------------------------------------ time
    def tick(self, wall_dt: float) -> None:
        """Advance by ``wall_dt`` real seconds (scaled by the speed) while running."""
        if not self.running:
            return
        sim = self.sim
        if not self._stepping:
            target = sim.now + min(MAX_TICK_S, wall_dt) * self.speed
        else:                                 # "step": jump to the next decision, else to the next event
            target = sim.next_request_time
            if target == math.inf:
                target = sim.next_event_time()
            if target == math.inf:
                self.running = self._stepping = False
                return
        if not self.waiting:
            self._decided = False
        try:
            remote = sim.allocator if self.source == "esp32" else None
            self.waiting = advance(sim, remote, target, self._halt)
        except Exception as exc:  # noqa: BLE001 - e.g. the board link dropped
            self._fail(exc)
            return
        if self.waiting:
            return
        if self._decided and (self.pause_on_decision or self._stepping):
            self.running = False
        if self._stepping and (self._decided or sim.next_request_time == math.inf):
            self.running = self._stepping = False
        if self._file is not None and self._finished():
            self.running = self._stepping = False
            self.message = f"Finished {self._file[0]}: every request is delivered."
            self._log(self.message, "done")

    def _halt(self) -> bool:
        if self._decided and (self.pause_on_decision or self._stepping):
            return True
        return self._file is not None and self._finished()

    def _finished(self) -> bool:
        """The same end condition as the batch run (``Simulation.run``)."""
        sim = self.sim
        deadline = sim.last_request_time + self.cfg.simulation.drain_timeout_s
        due = sim.next_event_time()
        if sim.outstanding and due != math.inf and due <= deadline:
            return False
        return due == math.inf or not any(e.in_door_phase for e in sim.elevators)

    def _fail(self, exc: Exception) -> None:
        log.warning("allocator failed: %s", exc)
        self.running = self._stepping = self.waiting = False
        if self.source == "python":
            self.message = f"The simulation stopped: {exc}"
        elif isinstance(exc, FirmwareOutdatedError):
            self._give_up_board(exc)
        elif self.source == "esp32":
            self._lose(str(exc))
        else:
            failed, self.source = SOURCE_NAMES[self.source], "python"
            self.reset()
            self.message = f"{failed} stopped answering ({exc}). Restarted with the Python twin."

    def _lose(self, reason: str) -> None:
        """Pause and keep the run: the page offers to reconnect or to continue with Python."""
        self.running = self._stepping = self.waiting = False
        self.down = True
        self.message = f"The board link dropped ({reason}). The run is paused."
        self._log(self.message, "warn")

    def _give_up_board(self, exc: FirmwareOutdatedError) -> None:
        """The board cannot decide for this program: keep the run, and let the Python twin decide."""
        self._continue_python()
        self.message = f"{exc} The Python twin takes over. Press play."
        self._log(self.message, "warn")

    def _resume(self) -> None:
        try:
            allocator = self._board_allocator()
        except FirmwareOutdatedError as exc:
            self._give_up_board(exc)
            return
        allocator.resume(self.sim.allocator.history)
        self._adopt(allocator)
        self.down = False
        self.message = "Reconnected: the board is up to date. Press play to continue."

    def _link_changed(self) -> None:
        if self.session.state is LinkState.CONNECTED:
            if self.down:
                self._resume()
            elif self.prefer_board and self.source != "esp32":
                self.source = "esp32"
                self.reset()
            self.prefer_board = False
        elif self.source == "esp32" and not self.down:
            self._lose(self.session.error or "disconnected")

    # ------------------------------------------------------------ reports
    def _on_decision(self, d: Decision) -> None:
        asked = self.sim.by_request_id[d.request_id].request_time

        def since(t: float | None) -> float | None:
            return None if t is None else t - asked

        cars = [{"id": c.elevator_id, "score": c.score, "marginal": c.marginal,
                 "wait": since(c.board), "journey": since(c.arrival)} for c in d.cars]
        self._events.append(("decision", {"request": d.request_id, "src": d.src, "dst": d.dst, "mode": d.mode,
                                          "source": d.source, "winner": d.winner, "t": asked, "cars": cars}))

    def _on_sim_event(self, ev: SimEvent) -> None:
        p = ev.passenger
        name = self.cfg.elevators[ev.car_id].id if ev.car_id is not None else ""
        if ev.kind == "request":
            self._decided = True
            self._active[p.pid] = p
            self._log(f"{p.request_id}: floor {p.src} to {p.target}, take {name}")
        elif ev.kind == "board":
            first = p.first_request_time if p.first_request_time is not None else p.request_time
            self._totals["boarded"] += 1
            self._totals["wait"] += p.board_time - first
            self._totals["wait_max"] = max(self._totals["wait_max"], p.board_time - first)
        elif ev.kind == "alight":
            self._active.pop(p.pid, None)
            self._totals["delivered"] += 1
            self._totals["journey"] += p.person_journey_time
        elif ev.kind == "left":
            self._active.pop(p.pid, None)
            self._log(f"{name} is full: {p.request_id} calls again", "warn")

    def _log(self, text: str, kind: str = "info") -> None:
        self._events.append(("log", {"t": self.sim.now if self.sim else 0.0, "text": text, "kind": kind}))

    def drain_events(self) -> list[tuple[str, dict]]:
        """Events since the last call: ``reset``, ``decision`` and ``log``."""
        events, self._events = self._events, []
        return events

    def hello(self) -> dict:
        """What never changes while the server runs."""
        b = self.cfg.building
        return {"building": b.name, "floors": list(b.floors), "lobby": b.lobby_floor,
                "cars": [{"id": e.id, "floors": list(e.floors), "cap": self.cfg.capacity(e)} for e in b.elevators],
                "algorithms": list(ALGORITHMS), "presets": [TRAFFIC_OFF, *PRESETS], "samples": list(SAMPLES)}

    def snapshot(self) -> dict:
        """The current state of the building, cheap enough to send many times a second."""
        sim, totals = self.sim, self._totals
        waiting = sum(1 for p in self._active.values() if p.state is PassengerState.WAITING)
        delivered, boarded = totals["delivered"], totals["boarded"]
        return {
            "t": round(sim.now, 3), "running": self.running, "waiting": self.waiting, "speed": self.speed,
            "algorithm": self.algorithm, "allocator": self.source, "allocators": self.allocators(),
            "traffic": self.traffic, "parking": self.parking, "pause_on_decision": self.pause_on_decision,
            "cars": [self._car(e) for e in sim.elevators],
            "people": [{"id": p.pid, "floor": p.src, "dst": p.target, "state": p.state.value, "car": p.car_id}
                       for p in self._active.values()],
            "metrics": {"waiting": waiting, "riding": len(self._active) - waiting, "delivered": delivered,
                        "wait_avg": totals["wait"] / boarded if boarded else None, "wait_max": totals["wait_max"],
                        "journey_avg": totals["journey"] / delivered if delivered else None},
            "file": None if self._file is None else {"name": self._file[0], "count": len(self._file[1])},
            "link": self._link(), "down": self.down, "message": self.message,
        }

    def _car(self, e) -> dict:
        now = self.sim.now
        y = e.display_floor(now)
        span = e.phase_end - e.phase_start
        part = min(1.0, max(0.0, (now - e.phase_start) / span)) if 0 < span < math.inf else 1.0
        door = {CarPhase.DOOR_OPENING: part, CarPhase.DWELL: 1.0, CarPhase.DOOR_CLOSING: 1.0 - part}.get(e.phase, 0.0)
        ahead = next((s.floor for s in e.plan if abs(s.floor - y) > 1e-6), None)
        if ahead is None and e.phase == CarPhase.MOVING and e.profile is not None:
            ahead = e.profile.target
        return {"y": round(y, 3), "door": round(door, 3), "load": e.load, "cap": e.capacity,
                "dir": 0 if ahead is None else (1 if ahead > y else -1), "queue": [s.floor for s in e.plan],
                "park": e.park_target}

    def _link(self) -> dict:
        """Level and text of the status pill: how the board is reached, its address and the round trip."""
        session = self.session
        local = {"level": "ok", "text": f"{SOURCE_NAMES[self.source]} · no board", "way": "", "host": "", "rtt": None}
        if session is None:
            return local
        host = session.host
        way = "Direct" if host == AP_HOST else f"Network {self.board_ssid}".rstrip()
        link = {"way": way, "host": host, "rtt": None}
        if session.state is LinkState.CONNECTED:
            rtt = round(session.rtt_ms, 1)
            return {**link, "level": "ok", "text": f"{way} · {host} · {rtt:.1f} ms", "rtt": rtt}
        if session.state is LinkState.CONNECTING:
            return {**link, "level": "busy", "text": f"Connecting · {host}"}
        if self.down or session.state is LinkState.LOST:
            return {**link, "level": "error", "text": f"Link lost · {way} · {host}"}
        if session.error:
            return {**link, "level": "error", "text": f"No answer · {host}"}
        return local
