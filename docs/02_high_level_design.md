# 2. High-level design (Task 3)

The class agreed on one **JSON contract** ([`contract/CONTRACT.md`](../contract/CONTRACT.md)) so that
every team's simulator and allocator can be combined. The contract fixes four messages:

* `SimulationConfig`: seed and building (floors, elevators with their own floors, speed, acceleration,
  door times, capacity, and a random boarding time per person);
* `Request` (time, src, dst) → `Response` (which elevator);
* `ElevatorState`: where a car is, its stop queue, optionally persons and load.

The allocator only answers *which car*. The **building** (our simulator) decides the order of the
car's stops, opens doors, boards people, and reports `ElevatorState`.

The system runs in two modes that share **one algorithm specification**:

1. **Simulation (PC):** the simulator plays the building and the allocator runs in Python.
2. **Embedded (ESP32):** the allocator runs on the microcontroller. The simulator sends it the contract
   messages over WiFi, one JSON object per line.

The Python reference (`dispatch/planner.py`, `dispatch/allocator.py`, `simulator.py` in twin mode) and
the portable C++ core (`firmware/esp32_dispatcher/src/`: `planner.cpp`, `traffic.cpp`, `twin.cpp`, `sync.cpp`) are mirrored line by
line. The tests check that they make identical decisions and apply identical corrections (on the PC, with the C++ core as a
host build).

```mermaid
flowchart LR
  subgraph PC["PC - Python package elevator_sim (the building)"]
    BJ[config/building.json<br/>contract] --> CONF[config.py<br/>SimulationConfig]
    SJ[config/settings.json] --> CONF
    CONF --> GEN[generator.py]
    GEN -->|requests.csv| IO[io_formats.py]
    IO --> SIM[simulator.py<br/>discrete-event building]
    SIM --> CARS[elevator.py + sensors.py<br/>car state machines]
    SIM --> CC[car controller<br/>orders each car's stops]
    SIM -->|Request, ElevatorState| AL{{Allocator<br/>contract interface}}
    AL -->|Response| SIM
    AL --> TW[allocator.py<br/>TwinAllocator]
    TW --> TWIN[digital twin<br/>= Simulation twin=True]
    TW --> PLAN[planner.py<br/>best_insertion]
    TW --> SYNC[sync.py<br/>reports correct the twin]
    AL --> REM[remote.py<br/>RemoteAllocator]
    SIM --> OUT[output.csv + metrics.json]
    SIM --> WEB[web/<br/>3D page in the browser]
    SIM --> GUI[gui/<br/>classic window]
  end
  subgraph ESP["ESP32 firmware"]
    NET[WiFi TCP :5005<br/>+ USB serial] --> PH[protocol.cpp<br/>JSON lines]
    PH --> T2[twin.cpp + sync.cpp<br/>same digital twin]
    T2 --> PK[traffic.cpp<br/>same parking]
    T2 --> CORE[planner.cpp<br/>same MCI]
  end
  REM <-->|"WiFi TCP: contract JSON"| NET
  REM <-->|"stdin/stdout"| HOST[host_dispatcher<br/>same C++ compiled for PC]
```

## Components

| Component | Responsibility | Runs on |
|---|---|---|
| `contract` | Contract types, parsing, the 8 cross-field rules, message recognition by keys | PC |
| `config` | Contract building + project settings (traffic, objective weights, parking, GUI, ESP32 link) | PC |
| `generator` | Poisson request generator (phases, presets, floor weights, seed); draws only requests some car can serve | PC |
| `io_formats` | Contract `requests.csv` and `output.csv`, metrics JSON, scoring any team's output | PC |
| `simulator` | The building: event engine, car controller, random boarding, people left behind, `ElevatorState` reports | PC |
| `elevator` + `kinematics` | Car state machine, exact trapezoidal motion, doors, boarding, weight limit | PC (and twin) |
| `sensors` | Position/speed/load/door-obstruction/vibration telemetry | PC (simulated hardware) |
| `dispatch.planner` | **The allocation method**: plan evaluation + best insertion | PC and ESP32 (C++) |
| `dispatch.allocator` | `TwinAllocator`: digital twin, car choice per algorithm | PC and ESP32 (C++) |
| `dispatch.sync` | `TwinSync`: corrects the twin from the reports; late, lost and repeated reports, silent cars, buildings that do not park | PC and ESP32 (C++) |
| `dispatch.traffic` | Recent demand, traffic pattern, and where idle cars should wait | building, and twin on PC and ESP32 (C++) |
| `dispatch.remote` | Send the contract messages to the ESP32 over WiFi (or to the host build) | PC |
| `web` | The main interface: localhost server and 3D page with a decision board, calls, CSV loading and the board connection | PC (browser) |
| `board` | The one shared link to the ESP32: discovery, WiFi setup, session | PC |
| `gui` | The classic Tk window: animated building, destination kiosk, KPIs, car status, SVG snapshot | PC |
| `firmware` | WiFi/serial server, JSON parser, twin, planner and parking | ESP32 |

## Key design decisions

* **A digital twin inside the allocator.** The contract gives the allocator only a call and occasional
  `ElevatorState` reports, but MCI needs the full state (who is waiting, the stop order, door phases).
  The allocator therefore runs its own deterministic copy of the building, using the *mean* boarding
  time, and mirrors every decision it makes. Car motion is deterministic; only boarding times are
  random. So the twin is re-timed when a report shows that a stop ended (departure or idle), its
  stop list is re-ordered to the reported `queue`, and an idle car is placed at the reported `floor`. With no randomness
  the twin is exact, which is tested: zero corrections.
* **Reports may fail.** Late and repeated reports are recognised, lost ones are made up for by the next report, and a car that falls
  silent gets no calls for a while. The system still answers every call when no reports arrive at all.
* **The answer comes first.** The board sends the `Response` and only then decides where the idle cars should wait.
* **The building orders the stops.** Each car inserts a new passenger at the position of least
  marginal cost (the same planner). The twin replicates this. If another team's building orders stops
  differently, the reported `queue` corrects the twin (tested with a "selfish" building).
* **Fair, reproducible randomness.** Each request draws one standard-normal number from the contract
  seed, in request order. A person's boarding time is `max(min, mean + std·z)` for the car they get.
  So every algorithm faces the same people, and the same seed gives the same run.
* **Event-driven simulation** instead of fixed ticks: every timestamp is exact, and the GUI samples the
  engine in scaled real time with `advance_to(t)`.
* **Strategy pattern** (`Allocator`): the simulator does not know whether the decision is made by
  Python, by the host C++ build or by the real ESP32.
* **Observer pattern** (`Simulation.listeners`): the interfaces and loggers subscribe to request, board,
  alight, left-behind, stop and park events. `Allocator.decision_sink` reports the value of every car for a decision, so the
  3D page can show why a car was chosen, also when the ESP32 decided.
* **No dependencies** at runtime (stdlib + Tk; the 3D page brings its own copy of three.js, so it needs no internet). The firmware uses no heap and no Arduino APIs in its
  core, so it compiles unchanged on the PC.
