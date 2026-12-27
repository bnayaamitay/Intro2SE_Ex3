# Intro2SE_Ex3 — Smart Elevator System

Assignment 3, Introduction to Software Engineering (OOP/OOD), Ariel University.

An end-to-end **destination-dispatch** elevator system that follows the **class JSON contract**
([contract/CONTRACT.md](contract/CONTRACT.md)):

* an online allocation algorithm, **Marginal-Cost Insertion (MCI)** with smart parking of idle cars, that aims for the shortest total journey time
  (call → arrival)
* a **digital twin** of the building inside the allocator, kept in sync from the contract's `ElevatorState` reports
* an exact, event-driven **building simulator** with a **3D page in the browser** that shows every decision, and a classic window with a
  destination kiosk
* the same allocator in portable C++, built to run on an **ESP32** that the PC simulator talks to over **WiFi** using the contract messages (firmware 2.1.0 is tested as a host build on the PC; the measured run on a real ESP32-C6 used firmware 2.0.0 with the older algorithm, see
  [docs/07](docs/07_results.md))

**Result in short** (simulation, 20 floors, 4 cars): the mean journey is 21–35% shorter than with the best simple method (nearest car, greedy or
round robin) in six traffic scenarios, and 13–27% shorter if the building does not park its idle cars. Parking makes the cars travel more.
[All results and limits](docs/07_results.md)

```mermaid
flowchart LR
  B[building.json<br/>contract config] --> SIM[event-driven simulator<br/>= the building]
  R[requests.csv<br/>contract] --> SIM
  SIM <--> GUI[3D page or classic window]
  SIM -->|Request / ElevatorState| A{Allocator}
  A -->|Response| SIM
  A --> PY[Twin + MCI in Python]
  A -->|WiFi TCP, JSON lines| ESP[Twin + MCI in C++ on ESP32]
  SIM --> OUT[output.csv<br/>contract + metrics]
```

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # Python >= 3.10 (pyproject requires-python), no runtime deps
make native                                                  # build the C++ allocator for the PC
make test                                                    # run the whole test suite (about 3 minutes)

.venv/bin/python -m elevator_sim gui                         # interactive 3D simulator (web browser)
.venv/bin/python -m elevator_sim validate                    # check config/building.json against the contract
.venv/bin/python -m elevator_sim generate                    # → data/requests.csv (contract format)
.venv/bin/python -m elevator_sim simulate -r data/requests.csv          # → output/output.csv + metrics.json
.venv/bin/python -m elevator_sim simulate -r data/requests.csv -t subprocess   # decisions by the C++ build
.venv/bin/python -m elevator_sim simulate -r data/requests.csv -t tcp --host <board-ip>   # by the real ESP32 board (needs the board; <board-ip> is 192.168.4.1 on the board's own WiFi; on a shared network it is shown by Find boards, or use smartelevator.local)
.venv/bin/python -m elevator_sim score output/output.csv     # contract metrics of any team's output
.venv/bin/python -m elevator_sim benchmark                   # → docs/benchmark_results.md (or: python tools/benchmark.py)
.venv/bin/python -m elevator_sim -b challenge/four-elevators.config.json simulate -r challenge/requests.morning.csv   # challenge run
```

Use another team's building with `-b their_building.json` (any command).

## The web interface (3D)

```bash
.venv/bin/python -m elevator_sim gui                       # opens the browser; --no-browser only prints the address
.venv/bin/python -m elevator_sim -b challenge/four-elevators.config.json gui          # challenge building
.venv/bin/python -m elevator_sim gui -t tcp --host 192.168.4.1                        # start with the board deciding
.venv/bin/python -m elevator_sim gui --classic             # the Tk window described below
```

A localhost-only server; the page needs no internet.

* **Building:** cars, doors and people in 3D. A sign above every shaft names the floors the car serves, and floors it only passes are hatched.
  The parking floor of a free car is outlined.
* **Decision board:** the cost of every car for each call, computed by whoever decided, and one sentence why the winner won. A car
  without a value says why: it does not serve the floor, it is not its turn, or it stopped reporting.
* **Calls:** pick a floor (or click the building) and a destination, choose background traffic, or load a request CSV (samples, drag and drop, preview,
  errors with line numbers) and download `output.csv`.
* **Controls:** start / pause (space bar), run to the next decision, restart, speed; *Algorithm*, *Decided by* (Python twin, host C++ build, ESP32
  board), *Traffic*, *Smart parking* and *Pause on decision*. The start values come from `config/settings.json`
  ([docs/08](docs/08_parameters_and_formats.md)).

### Connecting the board (no cable)

Power the board from a wall charger or from this computer, then click the status pill (top right). The page never
opens the USB port.

* **Direct to board** - this computer joins `SmartElevator-ESP32` (password `elevator123`), either with the page's
  button (macOS; it asks first, and internet drops meanwhile) or from the Wi-Fi menu. Then it connects to
  `192.168.4.1`. A board that answers on the network is offered as the default; an address can be typed instead.
* **Shared Wi-Fi** - reach the board once on its own Wi-Fi, pick a network from the list the **board** sees (only the
  password is typed; 2.4 GHz only, no username logins), let the board join it, then move this computer there (the page
  asks first and reuses the password, which is kept in memory only). "Return to direct" joins the board's Wi-Fi again.
  Networks with a login page or device isolation do not work: use a phone hotspot or the direct way.

The pill always shows the way, the address and the round trip time. The board needs firmware 2.1.0 or newer; with an older version the page says that it must be flashed again. To let the board decide, choose
**ESP32 board** under *Decided by* (the run restarts); the decision board then says the ESP32 reported the values. If the link drops,
the run pauses and offers **Reconnect** (the board is brought up to date by replaying the messages so far) or
**Continue with Python** (the Python twin does the same). Both carry on from where the run stopped.

## The classic window (`gui --classic`)

* **Building (left):** a cut-away of the tower with a day/night sky (the clock starts at 07:00),
  glass shafts, cars with sliding doors and an ID band, counterweights moving against the cars, hoist
  cables, rotating sheaves and amber floor indicators in the machine room, and hall lanterns showing the
  car's next direction. Floors a car does not serve are walled off; basement floors sit below ground.
  **People** walk from the kiosk to the door of the car they were assigned, wait there, can be seen
  inside the car when its doors open, and walk away after arriving. Click any floor to stand there.
* **Kiosk (right):** a destination-control terminal. Choose the floor you are on (for example **13**,
  with ◀ ▶ or by clicking the building), press the destination on the keypad, and the screen tells you
  which elevator to take. It then follows your trip live: countdown to the car, riding, arrived, with
  the real wait and journey time and the prediction error. **My trips** lists every call you made.
* **Below:** live KPI tiles (average/max wait, average journey, delivered, waiting/riding, traffic
  rate), the event log and a car status table (position, speed, load, door, next stops).
* **Top bar:** start/pause (space bar), **Load requests…**, a **More ▾** menu (SVG snapshot, speed presets),
  speed ×0.5–×40, algorithm, allocator (*Python twin* / *ESP32 over WiFi* / *ESP32 host build*), background
  traffic preset, smart parking and the simulated clock. The bar wraps onto a second row on a narrow window, so
  nothing is cut off.
* **ESP32 link bar (under the top bar):** a status light and text - *Connected to ESP32 (PONG …) · host ·
  RTT x ms*, *Connecting…*, *Connection to the board was lost*, or *Not connected – using local Python
  allocator*. **Connect to ESP32…** opens the connection window; everything is managed from there, on any
  network, with no re-flashing:
  * **Board hotspot** - the board's own WiFi (`SmartElevator-ESP32` / `elevator123`, `192.168.4.1`) is always on.
    Join it from this computer (on macOS the optional *Join it for me* button does it, after a warning that you lose
    internet meanwhile) and connect.
  * **Same Wi-Fi** - no typing of the network name: *Scan* shows the networks the **board** sees (like the macOS
    Wi-Fi menu: signal bars, lock icon). Pick one, enter the password (open networks need none; WPA-Enterprise is
    greyed out, it needs a username) and press *Connect board to this Wi-Fi*; *Other network…* is only for hidden
    names. The board sees 2.4 GHz only, and open campus Wi-Fi with a login page or device isolation will not work:
    use a phone hotspot (on iPhone enable *Maximize Compatibility*). The board joins it next to its own WiFi and
    forgets it when powered off.
  * **USB cable** - optional fallback that sends the same commands over serial (`pip install pyserial` once).
    It is never needed: a wall charger is enough to power the board.
  * *Find boards* lists boards (it also shows the one you are connected to). The board serves one computer at a time
    and answers `ERR busy` to a second one.
  Network and serial work never blocks the window: a request waits for the board's answer while simulated time
  stands still. If the board is unreachable or the link drops mid-run, an error is shown and the GUI falls
  back to the local Python allocator and keeps running. `gui --classic -t tcp --host <ip>` connects
  automatically at start. The app never changes your computer's Wi-Fi except from the explicit, warned button above.
* **Load requests…:** pick a contract `requests.csv` (for example `challenge/requests.morning.csv`, which needs
  `-b challenge/four-elevators.config.json`); it is validated, the simulation restarts and the requests are
  replayed in simulated time. Errors are shown in a dialog.
* The right column scrolls and the bottom car-status table has scroll bars, so nothing is cut off on small
  screens.

## Repository layout

```
contract/                    the class contract: CONTRACT.md, JSON schema, example config
config/building.json         our building in contract format (seed, floors, elevators)  (Task 6)
config/settings.json         project settings the contract does not cover (traffic, weights, GUI, ESP32)
data/requests.csv            example request list in contract format                    (Task 7)
challenge/                   four-elevator challenge: building, morning requests, output_*.csv and
                             metrics_*.json per algorithm (*_esp32.* = host build of firmware 2.1.0,
                             *_esp32_board.* = real ESP32-C6 board with firmware 2.0.0, the older algorithm)
tools/benchmark.py           script wrapper for `elevator_sim benchmark` (writes docs/benchmark_results.md)
src/elevator_sim/
  contract.py                contract types, parsing and the 8 validation rules
  config.py                  SimulationConfig = contract + settings
  model.py                   Passenger, Stop, snapshots, InsertionSpec
  kinematics.py              exact trapezoidal motion (shared formulas with C++)
  elevator.py  sensors.py    car state machine (building side), cabin sensors
  simulator.py  metrics.py   discrete-event building, car controller, KPIs
  generator.py               Poisson request generator + presets
  io_formats.py              requests.csv / output.csv / metrics.json
  dispatch/planner.py        ★ the allocation method (evaluate + best insertion)
  dispatch/allocator.py      ★ contract allocator: digital twin + MCI
  dispatch/sync.py           keeps the twin in line with the reports (late, lost, silent cars)
  dispatch/traffic.py        traffic-pattern learning + idle-car parking
  dispatch/remote.py         allocator on the ESP32 / host build (TCP, subprocess)
  gui/                       classic window: app, building_view, kiosk, sprites, theme, svg_export, connect dialog + presenter
  board/                     link to the ESP32: WIFI protocol, discovery, provisioning, the one shared session
  web/                       localhost server, engine thread, connection wizard and the static 3D page
  benchmark.py  cli.py
firmware/esp32_dispatcher/   Arduino sketch + portable C++ core (planner, traffic, twin, sync, json, protocol, wifi_ctl)
firmware/host/               the same core compiled for the PC (tests, subprocess transport)
tests/                       pytest suite (contract, unit, property-based, integration, C++ parity, GUI)
docs/                        design documents and results
```

## Assignment tasks → where to find them

| # | Task | Where |
|---|---|---|
| 1 | Repository | this repo ([layout](#repository-layout)) |
| 2 | Optimization problem | [docs/01_problem_definition.md](docs/01_problem_definition.md) |
| 3 | High-level design | [docs/02_high_level_design.md](docs/02_high_level_design.md) |
| 4 | Low-level design (classes, methods) | [docs/03_low_level_design.md](docs/03_low_level_design.md) |
| 5 | Allocation method | [docs/04_allocation_algorithm.md](docs/04_allocation_algorithm.md), `dispatch/` ([planner](src/elevator_sim/dispatch/planner.py), [allocator](src/elevator_sim/dispatch/allocator.py), [traffic](src/elevator_sim/dispatch/traffic.py), [sync](src/elevator_sim/dispatch/sync.py)) |
| 6 | Simulation parameters (JSON) | [config/building.json](config/building.json), [config/settings.json](config/settings.json), [docs/08_parameters_and_formats.md](docs/08_parameters_and_formats.md) |
| 7 | Request list + auto-generator | [generator.py](src/elevator_sim/generator.py), `elevator_sim generate`, [data/requests.csv](data/requests.csv), [format](docs/08_parameters_and_formats.md) |
| 8 | Full simulation + GUI | [simulator.py](src/elevator_sim/simulator.py), [web/](src/elevator_sim/web/) (3D page), [gui/](src/elevator_sim/gui/) (classic window), `elevator_sim gui` |
| 9 | Testing strategy | [docs/05_testing_strategy.md](docs/05_testing_strategy.md), [tests/](tests/), `make test` |
| 10 | Output format | [io_formats.py](src/elevator_sim/io_formats.py), [docs/08_parameters_and_formats.md](docs/08_parameters_and_formats.md), example: [challenge/output_mci.csv](challenge/output_mci.csv) |
| 11 | ESP32 implementation over WiFi | [firmware/](firmware/), [docs/06_protocol_and_esp32.md](docs/06_protocol_and_esp32.md); real board run with firmware 2.0.0: [metrics](challenge/metrics_esp32_board.json), [output](challenge/output_esp32_board.csv) |
| 12 | Conclusions | [docs/07_results.md](docs/07_results.md) (incl. the four-elevator challenge), [docs/benchmark_results.md](docs/benchmark_results.md), [docs/version_comparison.csv](docs/version_comparison.csv), [challenge/](challenge/) |

## License

Apache License 2.0. See [LICENSE](LICENSE).
