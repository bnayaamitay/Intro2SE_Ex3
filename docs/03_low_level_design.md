# 3. Low-level design: classes and public methods (Task 4)

```mermaid
classDiagram
  class ContractConfig { +seed +building: BuildingSpec +load(path)$ +from_dict(d)$ +to_dict() }
  class BuildingSpec { +name +floors +elevators +lobby_floor +can_serve(src,dst) +elevator_index(id) }
  class ElevatorSpec { +id +floors +initial_floor +max_weight_kg +max_persons +door_open_s +door_close_s +max_speed +acceleration +boarding +serves(f) }
  class BoardingTime { +mean +std +min +sample(z) }
  class Request { +time_s +request_id +src +dst +direction }
  class Response { +request_id +elevator_id }
  class ElevatorState { +elevator_id +time_s +floor +queue +persons +load_kg }
  class SimulationConfig { +contract +settings +load(building, settings)$ +with_overrides() +with_seed() +capacity(e) }
  class Settings { +traffic +passengers +dispatcher +sensors +simulation +remote +output }
  class Passenger { +pid +request_id +src +target +board_s +car_id +state +board_time +arrival_time +predicted_wait +predicted_journey }
  class Stop { +floor +pickups +dropoffs +park }
  class Elevator {
    +name +spec +phase +floor +plan +onboard
    +position(t) +last_floor(t) +state(now) ElevatorState
    +insert(p, spec, now, hooks) +park(floor, now) +on_event(now, hooks)
  }
  class Simulation {
    +now +elevators +passengers +events +listeners +twin
    +add_request(req) +call_now(src, dst) Passenger
    +register(req) +admit(p, car_id)
    +step() +advance_to(t) +run() SimulationResult +view()
  }
  class Allocator { <<abstract>> +configure(cfg) +on_request(req) Response +on_state(st) +close() }
  class TwinAllocator { +twin: Simulation +params +mode +corrections }
  class RemoteAllocator { +transport +latencies_ms +stats() }
  class Transport { <<abstract>> +send(line) +receive() +request(line) }
  class TcpTransport
  class SubprocessTransport
  class PlannerParams { +from_config(cfg, i)$ +serves(src,dst) +dwell(na,nb) }
  class TrafficAnalyzer { +record() +demand(now) +snapshot(now) }
  class ParkingPolicy { +choose(car_id, view, targets, served) }
  class RequestGenerator { +generate(t0, t1, prefix) }
  class ElevatorApp
  class BuildingCanvas { +attach(sim) +redraw() +notify_alight() +show_ticket() }
  class Kiosk { +set_source(f, reachable) +set_trip(p) +update_live(now) }

  ContractConfig *-- BuildingSpec
  BuildingSpec *-- "1..16" ElevatorSpec
  ElevatorSpec *-- BoardingTime
  SimulationConfig *-- ContractConfig
  SimulationConfig *-- Settings
  Simulation "1" *-- "K" Elevator
  Simulation "1" *-- "*" Passenger
  Simulation o-- Allocator
  Simulation *-- TrafficAnalyzer
  Simulation *-- ParkingPolicy
  Elevator "1" *-- "*" Stop
  Allocator <|-- TwinAllocator
  Allocator <|-- RemoteAllocator
  TwinAllocator *-- Simulation : twin
  TwinAllocator ..> PlannerParams
  RemoteAllocator o-- Transport
  Transport <|-- TcpTransport
  Transport <|-- SubprocessTransport
  Allocator ..> Request
  Allocator ..> Response
  Allocator ..> ElevatorState
  ElevatorApp *-- BuildingCanvas
  ElevatorApp *-- Kiosk
  ElevatorApp ..> Simulation
```

## Main classes

### `contract`: the shared contract
| Item | Description |
|---|---|
| `ContractConfig.load(path)` / `from_dict(d)` | parse and validate a config: exact key sets, types, the 8 rules; `ContractError` otherwise |
| `ContractConfig.to_dict()` | lossless round trip (keeps the original `{min,max}` or array form of `floors`) |
| `Request`, `Response`, `ElevatorState` | message dataclasses with `to_dict()` / `from_dict()` |
| `validate_request(req, building)` | rule 6: floors exist and one car serves both |
| `validate_response(resp, req, building)` | rule 8: the chosen car serves both floors |
| `message_kind(d)` | `config` / `request` / `response` / `state`, from the key set |
| `BoardingTime.sample(z)` | `max(min, mean + std·z)` |

### `config.SimulationConfig`
| Method | Description |
|---|---|
| `load(building=None, settings=None)` | contract building + project settings; validated |
| `with_overrides(contract=None, **sections)` | validated copy with a new building and/or settings sections |
| `with_seed(seed)` | copy with another contract seed |
| `capacity(e)` | persons the planner may load: `min(max_persons, max_weight_kg // mean_weight_kg)` |

### `elevator.Elevator`: state machine `IDLE → MOVING → DOOR_OPENING → DWELL → DOOR_CLOSING`
| Method | Description |
|---|---|
| `insert(p, spec, now, hooks)` | insert the passenger into the plan, then re-plan the motion (re-target a moving car, extend the dwell, re-open closing doors) |
| `on_event(now, hooks)` | advance the state machine at `next_event_time()`; boarding uses each person's `board_s`; over the weight limit → left behind |
| `park(floor, now)` | send an idle car to a parking floor |
| `position(t)`, `last_floor(t)` | exact (x, v); contract `floor` = current floor or the last floor passed |
| `state(now)` | the contract `ElevatorState` |
| `snapshot(now)`, `read_sensors(now)` | planner snapshot; noisy telemetry |

### `simulator.Simulation` (the building; also the twin with `twin=True`)
| Method | Description |
|---|---|
| `add_request(req)` | schedule a contract `Request` (validated by rule 6) |
| `call_now(src, dst)` | kiosk call at the current time; returns the `Passenger` with its car and predictions |
| `register(req)` | create the passenger (draws the standard-normal `z` and the weight) |
| `admit(p, car_id)` | **car controller**: insert into the chosen car at the cheapest position (`MODE_MARGINAL`) |
| `step()` / `advance_to(t)` / `run()` | process one event / all events up to `t` / until everyone has arrived |
| `listeners` | observers receiving `SimEvent(kind, time, car_id, passenger, stop, floor)` |

After a `Request` the simulator calls `allocator.on_request`, checks the `Response` (rule 8), admits the
person and reports `ElevatorState` for that car. Each car is also reported when it arrives at a floor,
departs and becomes idle. A person who does not fit (weight) calls again with id `<id>.r` after the
car leaves (contract §9).

### `dispatch`
| Item | Description |
|---|---|
| `Allocator` (ABC) | `configure(ContractConfig)`, `on_request(Request) -> Response`, `on_state(ElevatorState)`, `close()` |
| `TwinAllocator(settings, algorithm)` | digital twin + `choose_car`; `corrections` counts re-synchronisations |
| `choose_car(view, pv, params, mode, only)` | best (car, insertion) by `mode`; ties → lower car index |
| `reconcile(twin, i, state, last)` | departure / idle / arrival rules, `_reorder` to the reported queue, `_sanitize` |
| `RemoteAllocator(settings, transport, algorithm)` | the same interface over the JSON-line protocol |
| `planner.evaluate(car, plan, pax, prm, now)` | forward simulation of a plan → `PlanEvaluation(feasible, cost, end, board, arrival)` |
| `planner.best_insertion(car, plan, new, pax, prm, now, mode)` | exhaustive insertion search in one car (returns `None` if the car does not serve both floors) |
| `TrafficAnalyzer`, `ParkingPolicy` | demand window; idle car parking (k-median over served floors) |
| `create_allocator(cfg, algorithm, transport)` | factory: `none` → Python, `tcp` / `subprocess` → C++ |

### `generator`, `io_formats`, `metrics`
* `RequestGenerator(cfg).generate(t0, t1, prefix)`: piece-wise Poisson arrivals, zero-padded ids,
  re-draws pairs that no car serves.
* `write_requests` / `read_requests` (strict header, sorted, unique ids), `write_output` / `read_output`,
  `metrics_from_output` (contract §12 metrics from the CSV alone), `requests_from_output`, `write_metrics`.
* `compute_metrics`: wait / ride / journey statistics, left behind, prediction error, stops and distance per car.

### `gui`
| Class | Description |
|---|---|
| `ElevatorApp` | window, toolbar, wiring (kiosk ↔ simulation ↔ views), KPIs, log, car table |
| `BuildingCanvas` | the animated building: static layer (sky, structure, shafts) + dynamic layer (cars, people, lanterns, indicators) |
| `Kiosk` | destination terminal: source selector, round keypad, live trip display |
| `sprites` | drawing primitives (person, car, sheave, cloud, LED text, kiosk, plant) |
| `svg_export.canvas_to_svg` | snapshot of a canvas as SVG |

### Firmware (C++, namespace `sed`)
* `planner`: `Params` (per car, with served floors), `World`, `Result dispatch(world, params[], newIdx, mode, onlyCar)`.
* `twin`: `Twin::onRequest(...)`, `Twin::onState(...)`, plus the private state machine, parking and reconcile.
* `json`: `Json::parse`, `get`, `at`, `isInt`, `strEq`, `onlyKeys`.
* `protocol`: `ProtocolHandler::handle(line, out, size, micros)`.
