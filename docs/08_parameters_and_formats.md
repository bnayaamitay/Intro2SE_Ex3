# 8. Simulation parameters (Task 6) and file formats (Tasks 7, 10)

The parameters live in two JSON files:

* [`config/building.json`](../config/building.json): the **class contract** `SimulationConfig`, shared by
  all teams. The authoritative description is [`contract/CONTRACT.md`](../contract/CONTRACT.md), with
  the JSON schema in `contract/elevator-contract.schema.json`.
* [`config/settings.json`](../config/settings.json): everything specific to this project that the
  contract does not cover.

Both are validated on load: an unknown key or an impossible value stops the program with a clear message.

## 8.1 `config/building.json` (contract)

Units: seconds, **floors** (distance), floors/s, floors/s², kg.

| Key | Our value | Meaning |
|---|---|---|
| `seed` | `42` | seed for all randomness (boarding times, weights) |
| `building.name` / `address` | `Ariel Tower` / … | display |
| `building.floors` | `{"min": 0, "max": 19}` | a range or an explicit array; negative floors allowed |
| `building.metadata.lobby_floor` | `0` | main entrance (default: 0 if it exists, else the lowest floor) |
| `elevators[].id` | `E1`…`E4` | unique |
| `elevators[].floors` | all | the floors this car serves (subset of the building) |
| `elevators[].initial_floor` | `0` | where the car starts |
| `elevators[].max_weight_kg` / `max_persons` | `1000` / `13` | limits; the planner plans for a weight-safe number of people, 12 here (`SimulationConfig.safe_capacity`) |
| `elevators[].door_open_s` / `door_close_s` | `2.0` / `2.5` | door times |
| `elevators[].max_speed_floors_per_s` | `0.7` | ≈ 2.5 m/s with 3.5 m floors |
| `elevators[].acceleration_floors_per_s2` | `0.3` | ≈ 1 m/s² |
| `elevators[].boarding_time_s` | `{mean 1.0, std 0.3, min 0.4}` | time for one person to board (also used for alighting) |

## 8.2 `config/settings.json` (project)

### `traffic` (request generator)
| Key | Default | Meaning |
|---|---|---|
| `duration_s` | `3600` | length of the generated traffic |
| `preset` | `null` | `up_peak`, `down_peak`, `lunch`, `interfloor`, `light`, `heavy`, `full_day`; overrides `phases` |
| `floor_weights` | `null` | relative attractiveness of each floor, `{"floor": weight}` (`null` = uniform) |
| `phases[]` | 4 phases | `{name, start_s, end_s, rate_per_min, mix:{up, down, inter}}`: a Poisson rate per phase and a mix of call types |

### `passengers`
| Key | Default | Meaning |
|---|---|---|
| `mean_weight_kg`, `weight_stddev_kg` | `75`, `12` | person weight (load sensor, weight limit, safe capacity) |

### `dispatcher`
| Key | Default | Meaning |
|---|---|---|
| `algorithm` | `"mci"` | `mci` (ours), `greedy`, `nearest`, `round_robin` |
| `objective.wait_weight` / `ride_weight` | `1.0` / `1.0` | weights of waiting and riding time (1/1 = journey time) |
| `objective.fairness_threshold_s` / `fairness_weight` | `60` / `0.05` | quadratic penalty for waits above the threshold |
| `objective.route_end_weight` | `0.1` | look-ahead: cost per second until the car is free again … |
| `objective.route_end_load_weight` | `0.2` | … plus this much for each call per minute per car |
| `constraints.monotone_ride` | `false` | forbid riding in the wrong direction |
| `parking.enabled` | `true` | send idle cars to where the next call can be reached quickly |
| `parking.idle_delay_s` | `0.0` | idle time before parking |
| `parking.demand_window_s` | `600` | sliding window of the traffic analyzer |
| `parking.lobby_prior_weight` | `1.0` | prior demand at the lobby (as if 1 recent call) |
| `parking.uniform_prior_weight` | `0.2` | prior demand at every floor, in calls |
| `parking.unavailable_prob` | `0.3` | chance that the nearest car cannot take the next call (0 ≤ p < 1) |
| `parking.busy_weight` | `0.5` | share of a busy car's remaining work that counts as its delay |
| `parking.min_gain_s` | `0.2` | move only if the expected response time drops by more than this |

The `dispatcher` values and `mean_weight_kg` are sent to the ESP32 with `SETTINGS` ([06](06_protocol_and_esp32.md)). The five keys
`route_end_load_weight`, `uniform_prior_weight`, `unavailable_prob`, `busy_weight` and `min_gain_s` need firmware 2.1.0.

### `sensors`, `simulation`, `remote`, `output`
| Key | Default | Meaning |
|---|---|---|
| `sensors.position_noise_floors`, `speed_noise` | `0.002`, `0.003` | Gaussian telemetry noise |
| `sensors.door_obstruction_probability` / `delay_s` | `0.0` / `3.0` | chance and cost of an obstructed door cycle |
| `sensors.vibration_alarm_rms` | `0.35` | vibration alarm threshold |
| `simulation.drain_timeout_s` | `1800` | stop at most this long after the last request |
| `simulation.gui_tick_ms` / `gui_default_speed` | `33` / `4.0` | GUI refresh interval and initial speed-up |
| `remote.transport` | `"none"` | `none` (Python), `tcp` (ESP32 over WiFi), `subprocess` (C++ host build) |
| `remote.host` / `port` / `timeout_s` | `192.168.4.1` / `5005` / `3.0` | ESP32 address |
| `remote.native_binary` | `build/host_dispatcher` | host build path |
| `output.requests_csv` / `output_csv` / `metrics_json` | `data/…`, `output/…` | default paths |

## 8.3 Request list (Task 7): `requests.csv` (contract §11)

Create one with `python -m elevator_sim generate [--preset P --duration S --seed N]`.

```
request_id,time_s,src,dst
R0001,10.20,0,6
R0002,12.73,0,13
```

* sorted by `time_s`, then `request_id`; ids are unique (zero-padded, so text order = numeric order)
* `src ≠ dst`, both floors exist, and at least one car serves both (rule 6)
* errors name the file, the line and the column. `python -m elevator_sim validate -r requests.csv` checks a file, also for requests that
  no car can serve; the 3D page shows the same checks before a run starts

## 8.4 Simulator output (Task 10): `output.csv` (contract §12)

The first four columns are the request; then the car, the event and the floor. Each request produces
three rows: `ASSIGN` (at the call, at `src`), `PICKUP` (boarding, at `src`) and `DROPOFF` (arrival, at `dst`).
In addition, every door-open exchange of a car stop gets one `STOP` row: `time_s` = the moment the people
in that row boarded or left (the moment the doors finish opening, or a later moment in the same dwell for
a passenger whose call arrived while the doors were already open: a late boarder gets a `STOP` row of their own),
`floor` = that floor (`src` and `dst` repeat it), `elevator_id` = the car, and `request_id` = the ids of
the requests boarding or leaving there, joined by `;` (`-` if nobody). Two invariants hold (tested):
every `PICKUP`/`DROPOFF` has a `STOP` row with the same car, floor and time, and no `STOP` row lists a
request before its `ASSIGN` time. There is at least one `STOP` row per car stop, so their number is at
least the sum of `stops_per_car` in `metrics.json`. `STOP` rows are ignored by the metric computation.

The request CSV column `dst` is the assignment's "target" floor (`target` in the code and the contract
text); the output file keeps the column name `dst`.

```
request_id,time_s,src,dst,elevator_id,event,floor
R0001,10.20,0,6,E1,ASSIGN,0
R0001,12.20,0,6,E1,PICKUP,0
R0002,12.73,0,13,E2,ASSIGN,0
```

Rows are sorted by time (ties: ASSIGN < PICKUP < DROPOFF < STOP, then id). A person left behind because of
the weight limit gets no PICKUP for the original id; their new call `<id>.r` gets its own three rows.
`python -m elevator_sim score output.csv` computes the contract metrics (mean wait = PICKUP − ASSIGN,
ride = DROPOFF − PICKUP, total = DROPOFF − ASSIGN) from the file alone.

`output/metrics.json` summarises the run: mean, median, p95 and max of wait, ride and journey; total
journey time (the objective); people left behind; prediction error; stops and distance per car; twin
corrections (`twin_corrections`, top level for every run); `door_obstructions` and `sensor_alarms` (alarm
name -> count; `OVERLOAD`, `VIBRATION`, `DOOR_OBSTRUCTED`, sampled in the cruise and at each door closing);
and, for runs through the C++ core, a `remote` block with the round trip, the compute time of an answer (`device_compute_us_avg`) and of the
parking after it (`device_parking_us_avg`, since 2.1.0; both are whole microseconds, rounded down).
`remote.target` says what answered: `host build` (the firmware core compiled for the PC, over a pipe or
loopback TCP; the algorithm is then labelled `<alg>@host-firmware`) or `esp32 board`.
