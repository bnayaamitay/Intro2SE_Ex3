# 2. High-level design (Task 3)

The system has to work in two modes:

1. **Simulation (PC)**: evaluate allocation methods on synthetic or recorded traffic and visualise them.
2. **Embedded (ESP32)**: the allocation decision runs on a microcontroller. The PC simulator plays the
   role of the building: it sends each source→destination request to the ESP32 and applies the answer.

Both modes share **one algorithm specification**. The Python reference (`dispatch/planner.py`) and the
portable C++ core (`firmware/esp32_dispatcher/src/planner.cpp`) are mirrored line by line. The test
suite proves that the two make identical decisions.

```mermaid
flowchart LR
  subgraph PC["PC - Python package elevator_sim"]
    CFG[config/simulation.json] --> CONF[config.py<br/>SimulationConfig]
    CONF --> GEN[generator.py<br/>RequestGenerator]
    GEN -->|time,src,target CSV| IO[io_formats.py]
    IO --> SIM[simulator.py<br/>discrete-event engine]
    SIM --> CARS[elevator.py<br/>car state machines + sensors.py]
    SIM -->|BuildingView snapshot| DISP{{Dispatcher<br/>strategy interface}}
    DISP --> LOCAL[algorithms.py<br/>MCI / greedy / nearest / RR]
    LOCAL --> PLAN[planner.py<br/>evaluate + best_insertion]
    DISP --> TRAF[traffic.py<br/>pattern learning + parking]
    DISP --> REM[remote.py<br/>RemoteDispatcher]
    REM --> PROTO[protocol.py<br/>line protocol]
    SIM --> OUT[allocation CSV + metrics JSON]
    SIM --> GUI[gui/app.py<br/>Tk GUI + kiosk]
    SIM --> BENCH[benchmark.py]
  end
  subgraph ESP["ESP32 firmware"]
    NET[WiFi TCP server :5005<br/>+ USB serial] --> PH[protocol.cpp<br/>ProtocolHandler]
    PH --> CORE[planner.cpp<br/>same MCI algorithm]
  end
  PROTO <-->|"WiFi TCP: REQ / ASSIGN"| NET
  PROTO <-->|"stdin/stdout"| HOST[host_dispatcher<br/>same C++ compiled for PC]
```

## Components

| Component | Responsibility | Runs on |
|---|---|---|
| `config` | Load and validate the class-agreed JSON parameters | PC |
| `generator` | Poisson request generator (phases, presets, floor weights, seed) | PC |
| `io_formats` | Request list / allocation output CSV, metrics JSON | PC |
| `simulator` | Discrete-event engine, request queue, observers, run-to-completion | PC |
| `elevator` + `kinematics` | Car state machine, exact trapezoidal motion, doors, boarding | PC |
| `sensors` | Position/speed/load/door-obstruction/vibration telemetry and alarms | PC (simulated hardware) |
| `dispatch.planner` | **The allocation method**: plan evaluation + best insertion | PC and ESP32 (C++) |
| `dispatch.algorithms` | Strategies: MCI (ours) and baselines | PC |
| `dispatch.traffic` | Traffic-pattern detection and idle-car parking | PC (building controller) |
| `dispatch.remote` + `protocol` | Send requests to the ESP32 over WiFi (or to the host build) | PC |
| `gui` | Animated building, destination kiosk, statistics, sensor telemetry | PC |
| `firmware` | WiFi/serial server and protocol handler around the same C++ core | ESP32 |

## Key design decisions

* **Event-driven simulation** instead of fixed ticks. Every timestamp is exact. The planner's predictions
  match the simulation to 1e-6 s when no new calls arrive, and that is tested. The GUI simply samples the
  engine in scaled real time with `advance_to(t)`.
* **Stateless dispatcher protocol.** Every `REQ` carries a full snapshot of the building (car states,
  plans, passengers). The ESP32 keeps no model that could drift out of sync, a dropped connection loses
  nothing, and several simulators can share one board.
* **Strategy pattern** (`Dispatcher`): the simulator does not know whether the decision is made by
  Python, by the host C++ build or by the real ESP32.
* **Observer pattern** (`Simulation.listeners`): the GUI and loggers subscribe to request, board,
  alight, stop and park events.
* **No dependencies** at runtime (stdlib + Tk). The firmware core uses no heap and no Arduino APIs, so
  it compiles unchanged on the PC.
