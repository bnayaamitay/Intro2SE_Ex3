# Intro2SE_Ex3 — Smart Elevator System

Assignment 3, Introduction to Software Engineering (OOP/OOD), Ariel University.

An end-to-end **destination-dispatch** elevator system:

* an online allocation algorithm, **Marginal-Cost Insertion (MCI)**, that minimises total journey time (call → arrival)
* an exact, event-driven **building simulator** with an interactive **GUI and destination kiosk**
* the same algorithm in portable C++ running on an **ESP32**, which the PC simulator queries over **WiFi**

```mermaid
flowchart LR
  JSON[simulation.json] --> GEN[request generator] --> SIM[event-driven simulator]
  SIM <--> GUI[GUI + destination kiosk]
  SIM -->|snapshot + call| D{Dispatcher}
  D --> PY[MCI in Python]
  D -->|WiFi TCP| ESP[MCI in C++ on ESP32]
  SIM --> OUT[allocation CSV + metrics]
```

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # Python ≥ 3.10, no runtime deps
make native                                                  # build the C++ dispatcher for the PC
make test                                                    # 159 tests (≈1 min)

.venv/bin/python -m elevator_sim gui                         # interactive simulator
.venv/bin/python -m elevator_sim generate -o data/requests.csv
.venv/bin/python -m elevator_sim simulate -r data/requests.csv          # → output/allocation.csv + metrics.json
.venv/bin/python -m elevator_sim simulate -r data/requests.csv -t subprocess   # decisions by the C++ build
.venv/bin/python -m elevator_sim simulate -r data/requests.csv -t tcp --host 192.168.4.1   # by the ESP32
.venv/bin/python -m elevator_sim benchmark                   # → docs/benchmark_results.md
```

## The GUI

* **Left:** the 20-floor building. Each shaft shows its car with animated doors, its load (`5/13`),
  its planned stops (coloured ticks) and its parking target (`P`). Waiting passengers appear as dots
  on their floor, coloured by the car they were told to take.
* **Right (destination kiosk):** pick the floor you are standing on (for example **13**), then press
  the floor you want to reach. The display tells you which elevator to go to and predicts your wait
  and arrival. **My trips** follows each of your calls live: waiting → riding → arrived, with the real
  wait and journey times next to the prediction.
* **Below the kiosk:** building statistics, the detected traffic pattern, and live cabin-sensor
  telemetry (floor, speed, load kg, door state, alarms).
* **Top bar:** start/pause, speed ×0.5–×40, algorithm, allocator (*Python* / *ESP32 over WiFi* /
  *ESP32 host build*), background traffic preset, smart parking on/off.

## Repository layout

```
config/simulation.json        all simulation parameters (Task 6)
data/requests.csv             example time-based request list (Task 7)
src/elevator_sim/
  config.py                   typed + validated JSON
  model.py                    Request, Passenger, Stop, snapshots, Assignment
  kinematics.py               exact trapezoidal motion (shared formulas with C++)
  elevator.py  sensors.py     car state machine, cabin sensors
  simulator.py  metrics.py    discrete-event engine, KPIs
  generator.py                Poisson request generator + presets
  io_formats.py               request/allocation CSV, metrics JSON
  dispatch/planner.py         ★ the allocation method (evaluate + best insertion)
  dispatch/algorithms.py      MCI + baselines (greedy, nearest, round robin)
  dispatch/traffic.py         traffic-pattern learning + idle-car parking
  dispatch/remote.py          ESP32 / host-build dispatcher (TCP, subprocess)
  protocol.py                 PC ↔ ESP32 line protocol
  gui/app.py                  Tk GUI with the destination kiosk
  benchmark.py  cli.py
firmware/esp32_dispatcher/    Arduino sketch + portable C++ core (planner, protocol)
firmware/host/                the same core compiled for the PC (tests, subprocess transport)
tests/                        pytest suite (unit, property-based, integration, C++ parity, GUI)
docs/                         design documents and results
```

## Assignment tasks → where to find them

| # | Task | Where |
|---|---|---|
| 1 | Repository | this repo (`nissim` branch) |
| 2 | Optimization problem | [docs/01_problem_definition.md](docs/01_problem_definition.md) |
| 3 | High-level design | [docs/02_high_level_design.md](docs/02_high_level_design.md) |
| 4 | Low-level design (classes, methods) | [docs/03_low_level_design.md](docs/03_low_level_design.md) |
| 5 | Allocation method | [docs/04_allocation_algorithm.md](docs/04_allocation_algorithm.md), `dispatch/planner.py` |
| 6 | Simulation parameters (JSON) | [config/simulation.json](config/simulation.json), [docs/08_parameters_and_formats.md](docs/08_parameters_and_formats.md) |
| 7 | Request list + auto-generator | `generator.py`, `elevator_sim generate`, [data/requests.csv](data/requests.csv) |
| 8 | Full simulation + GUI | `simulator.py`, `gui/app.py`, `elevator_sim gui` |
| 9 | Testing strategy | [docs/05_testing_strategy.md](docs/05_testing_strategy.md), `tests/` |
| 10 | Output format (allocation + stop lines) | `io_formats.py`, [docs/08_parameters_and_formats.md](docs/08_parameters_and_formats.md) |
| 11 | ESP32 implementation over WiFi | `firmware/`, [docs/06_protocol_and_esp32.md](docs/06_protocol_and_esp32.md) |
| 12 | Conclusions | [docs/07_results.md](docs/07_results.md), [docs/benchmark_results.md](docs/benchmark_results.md) |

## License

Apache License 2.0. See [LICENSE](LICENSE).
