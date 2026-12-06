# 3. Low-level design: classes and public methods (Task 4)

```mermaid
classDiagram
  class SimulationConfig {
    +building: BuildingConfig
    +elevators: ElevatorConfig
    +traffic: TrafficConfig
    +dispatcher: DispatcherConfig
    +sensors: SensorConfig
    +remote: RemoteConfig
    +load(path)$ SimulationConfig
    +from_dict(data)$ SimulationConfig
    +to_dict() dict
    +with_overrides(**sections) SimulationConfig
    +validate()
  }
  class Request { +time +src +target +direction }
  class Passenger {
    +pid +request_time +src +target +car_id +state
    +board_time +arrival_time +predicted_wait +predicted_journey
    +wait_time() +ride_time() +journey_time()
  }
  class Stop { +floor +pickups +dropoffs +park +copy() }
  class Elevator {
    +car_id +phase +floor +plan: list~Stop~ +onboard
    +position(t) (x,v)
    +next_event_time() float
    +snapshot(now) CarSnapshot
    +apply_assignment(a, p, now, hooks)
    +park(floor, now)
    +on_event(now, hooks)
    +read_sensors(now) SensorReading
  }
  class MotionProfile { +duration +state_at(t) +distance_until(t) }
  class SensorSuite { +read(...) SensorReading +door_obstructed() bool }
  class Simulation {
    +now +elevators +passengers +stops +listeners
    +add_request(time, src, target, interactive)
    +call_now(src, target) Passenger
    +advance_to(t)
    +step() bool
    +run() SimulationResult
    +view() BuildingView
    +clear_pending()
  }
  class Dispatcher {
    <<abstract>>
    +name
    +observe_request(p)
    +assign(p, view)* Assignment
    +parking_floor(car_id, view, targets) int?
    +close()
  }
  class InsertionDispatcher { +mode }
  class MCIDispatcher
  class GreedyDispatcher
  class NearestCarDispatcher
  class RoundRobinDispatcher
  class RemoteDispatcher { +transport +latencies_ms }
  class Transport { <<abstract>> +request(line) str +close() }
  class TcpTransport
  class SubprocessTransport
  class TrafficAnalyzer { +record(t,src,dst) +demand(now) +snapshot(now) }
  class ParkingPolicy { +choose(car_id, view, targets) int? }
  class PlannerParams { +from_config(cfg)$ +dwell(na, nb) }
  class RequestGenerator { +generate(t0, t1) list~Request~ }
  class ElevatorApp { Tk GUI }

  Simulation "1" *-- "K" Elevator
  Simulation "1" o-- "1" Dispatcher
  Simulation "1" *-- "*" Passenger
  Elevator *-- MotionProfile
  Elevator *-- SensorSuite
  Elevator "1" *-- "*" Stop
  Dispatcher <|-- InsertionDispatcher
  InsertionDispatcher <|-- MCIDispatcher
  InsertionDispatcher <|-- GreedyDispatcher
  InsertionDispatcher <|-- NearestCarDispatcher
  InsertionDispatcher <|-- RoundRobinDispatcher
  Dispatcher <|-- RemoteDispatcher
  RemoteDispatcher o-- Transport
  Transport <|-- TcpTransport
  Transport <|-- SubprocessTransport
  Dispatcher *-- TrafficAnalyzer
  Dispatcher *-- ParkingPolicy
  InsertionDispatcher ..> PlannerParams
  RequestGenerator ..> SimulationConfig
  ElevatorApp ..> Simulation
```

## Main classes

### `config.SimulationConfig` (frozen dataclass tree)
| Method | Parameters | Returns / effect |
|---|---|---|
| `load(path)` | path to JSON | validated config; `ConfigError` on bad JSON, an unknown key or an impossible value |
| `from_dict(data)` | mapping | same |
| `to_dict()` |  | plain dict (round-trips through `from_dict`) |
| `with_overrides(**sections)` | e.g. `dispatcher=…` | validated copy |
| `initial_floors` (property) |  | starting floor per car |

### `model`: value objects
* `Request(time, src, target)`: one line of the request list (validated: `src ≠ target`, `time ≥ 0`).
* `Passenger`: life-cycle record (`WAITING → RIDING → DELIVERED`) with predicted and actual times.
* `Stop(floor, pickups, dropoffs, park)`: one stop of a car's plan.
* `CarSnapshot`, `PassengerView`, `BuildingView`: immutable snapshots handed to dispatchers.
* `InsertionSpec(pickup_index, pickup_merge, dropoff_index, dropoff_merge)` and
  `Assignment(car_id, spec, cost, predicted_wait, predicted_journey)`.
* `apply_insertion(plan, pid, src, dst, spec) -> new plan`.

### `kinematics`
* `rest_to_rest_time(d, vmax, a)`, `travel_time(x0, v0, target, vmax, a)`: closed-form trip times.
* `leg_directions(x0, v0, target, a)`: the directions moved during that trip (for `monotone_ride`).
* `MotionProfile(x0, v0, target, vmax, a)`: `duration`, `state_at(t)`, `distance_until(t)`.

### `elevator.Elevator`: state machine `IDLE → MOVING → DOOR_OPENING → DWELL → DOOR_CLOSING`
| Method | Description |
|---|---|
| `apply_assignment(a, p, now, hooks)` | insert the passenger into the plan, then re-plan the motion. This can re-target a moving car, extend the dwell, or re-open closing doors |
| `park(floor, now)` | send an idle car to a parking floor (pre-empted by any assignment) |
| `on_event(now, hooks)` | advance the state machine at `next_event_time()` |
| `position(t)`, `display_floor(t)` | exact (x, v) for drawing and snapshots |
| `snapshot(now)` | `CarSnapshot` for dispatchers |
| `read_sensors(now)` | noisy `SensorReading` (position, speed, load kg, door, vibration, alarms) |

### `simulator.Simulation`
| Method | Description |
|---|---|
| `add_request(time, src, target, interactive=False)` | schedule a call |
| `call_now(src, target)` | kiosk call at the current time (GUI); returns the `Passenger` with its assigned car |
| `step()` / `advance_to(t)` / `run()` | process one event / every event up to `t` / until all are delivered |
| `view()` | `BuildingView` snapshot |
| `listeners` | observers receiving `SimEvent(kind, time, car_id, passenger, stop, floor)` |

### `dispatch`
| Class | Method | Description |
|---|---|---|
| `Dispatcher` (ABC) | `assign(p, view) -> Assignment` | choose the car and the insertion for a new call |
|  | `observe_request(p)` | feed the traffic analyzer |
|  | `parking_floor(car_id, view, targets)` | where an idle car should wait |
| `MCIDispatcher` |  | marginal-cost insertion (ours) |
| `GreedyDispatcher`, `NearestCarDispatcher`, `RoundRobinDispatcher` |  | baselines |
| `RemoteDispatcher(cfg, transport, algorithm)` |  | delegates `assign` to the ESP32 |
| `planner.evaluate(car, plan, pax, prm, now, target_pid)` |  | simulate a plan and return `PlanEvaluation(feasible, cost, end_time, target_board, target_arrival)` |
| `planner.best_insertion(car, plan, new, pax, prm, now, mode)` |  | exhaustive insertion search inside one car |
| `TrafficAnalyzer.snapshot(now)` |  | rate and pattern (`up-peak`, `down-peak`, `inter-floor`, `mixed`, `idle`) |
| `create_dispatcher(cfg, algorithm, transport, parking)` |  | factory |

### `generator.RequestGenerator(cfg, seed)`
* `generate(t0=0, t1=None) -> list[Request]`: piece-wise Poisson arrivals with up/down/inter mixes.
* `with_preset(cfg, preset, duration, seed)`, `PRESETS`.

### `io_formats`
`write_requests`, `read_requests`, `write_allocation`, `read_allocation`, `write_metrics`, `requests_from_rows`.

### Firmware (C++, namespace `sed`)
* `Params`, `Pax`, `Stop`, `Car`, `World`: fixed-size structs (no heap; about 45 KB static).
* `travel_time`, `rest_to_rest_time`, `leg_directions`: same formulas as Python.
* `Result dispatch(const World&, const Params&, int newIdx, int onlyCar)`: the allocation.
* `ProtocolHandler::handle(line, out, size, micros)`: `PING`, `CFG`, `REQ`, `STATS`.
