# 8. Simulation parameters (Task 6) and file formats (Tasks 7, 10)

## 8.1 `config/simulation.json`

Every key is validated when the file is loaded. An unknown key or a physically impossible value stops
the program with a clear message.

### `building`
| Key | Default | Meaning |
|---|---|---|
| `name` | `"Tower A"` | display name |
| `num_floors` | `20` | floors are numbered `0 … num_floors-1` |
| `lobby_floor` | `0` | main entrance (source of up-peak traffic) |
| `floor_height_m` | `3.5` | floor-to-floor distance [m] |

### `elevators`
| Key | Default | Meaning |
|---|---|---|
| `count` | `4` | number of cars (1–16), named A, B, C, … |
| `capacity_persons` | `13` | hard capacity per car |
| `rated_load_kg` | `1000` | load-cell rating (overload alarm) |
| `max_speed_mps` | `2.5` | maximum speed [m/s] |
| `acceleration_mps2` | `1.0` | acceleration = deceleration [m/s²] |
| `door_open_time_s` | `2.0` | doors fully closed → fully open |
| `door_close_time_s` | `2.5` | doors fully open → fully closed |
| `boarding_time_s` | `1.0` | per passenger entering |
| `alighting_time_s` | `1.0` | per passenger leaving |
| `min_dwell_time_s` | `2.0` | minimum time the doors stay open |
| `initial_floors` | `[0,0,0,0]` | starting floor per car (`null` = all at the lobby) |

### `passengers`
| Key | Default | Meaning |
|---|---|---|
| `mean_weight_kg`, `weight_stddev_kg` | `75`, `12` | normal distribution, used by the load sensor |

### `traffic` (request generator)
| Key | Default | Meaning |
|---|---|---|
| `seed` | `42` | random seed (same seed → same requests) |
| `duration_s` | `3600` | length of the generated traffic |
| `preset` | `null` | `up_peak`, `down_peak`, `lunch`, `interfloor`, `light`, `heavy`, `full_day`; overrides `phases` |
| `floor_weights` | `null` | relative attractiveness of each floor (`null` = uniform) |
| `phases[]` | 4 phases | `{name, start_s, end_s, rate_per_min, mix:{up, down, inter}}`: a Poisson rate per phase and a mix of call types (lobby→up, up→lobby, floor→floor) |

### `dispatcher`
| Key | Default | Meaning |
|---|---|---|
| `algorithm` | `"mci"` | `mci` (ours), `greedy`, `nearest`, `round_robin` |
| `objective.wait_weight` / `ride_weight` | `1.0` / `1.0` | weights of waiting and riding time (1/1 = journey time) |
| `objective.fairness_threshold_s` / `fairness_weight` | `60` / `0.05` | quadratic penalty for waits above the threshold |
| `objective.route_end_weight` | `0.5` | look-ahead: cost per second until the car is free again |
| `constraints.monotone_ride` | `false` | forbid riding in the wrong direction |
| `parking.enabled` | `true` | send idle cars to the floors where demand is expected |
| `parking.idle_delay_s` | `3.0` | idle time before parking |
| `parking.demand_window_s` | `600` | sliding window of the traffic analyzer |
| `parking.lobby_prior_weight` | `1.0` | prior demand at the lobby (as if 1 recent call) |

### `sensors`
| Key | Default | Meaning |
|---|---|---|
| `position_noise_m`, `speed_noise_mps` | `0.005`, `0.01` | Gaussian sensor noise (telemetry only) |
| `door_obstruction_probability` | `0.0` | chance that a door-closing cycle is obstructed |
| `door_obstruction_delay_s` | `3.0` | extra closing time when obstructed |
| `vibration_alarm_rms` | `0.35` | vibration alarm threshold |

### `simulation`, `remote`, `output`
| Key | Default | Meaning |
|---|---|---|
| `simulation.drain_timeout_s` | `1800` | stop at most this long after the last request |
| `simulation.gui_tick_ms` / `gui_default_speed` | `40` / `5.0` | GUI refresh interval and initial speed-up |
| `remote.transport` | `"none"` | `none` (Python), `tcp` (ESP32 over WiFi), `subprocess` (C++ host build) |
| `remote.host` / `port` / `timeout_s` | `192.168.4.1` / `5005` / `2.0` | ESP32 address |
| `remote.native_binary` | `build/host_dispatcher` | host build path |
| `output.allocation_csv` / `metrics_json` | `output/…` | default output paths |

## 8.2 Time-based request list (Task 7)

`data/requests.csv`. Create one with `python -m elevator_sim generate [--preset P --duration S --seed N]`.

```
time,src,target
10.20,0,6
12.73,0,13
35.00,0,9
```

* `time`: seconds from the start of the simulation (sorted)
* `src`: the floor where the passenger enters the call
* `target`: the destination floor (`≠ src`)

## 8.3 Simulator output (Task 10)

`output/allocation.csv` uses **the same first three columns** as the request list, plus the allocation,
and adds **one line per stop** with the elevator id:

```
time,src,target,elevator,event,request_id,boarded,alighted,wait_s,journey_s
10.20,0,6,A,REQUEST,0,,,2.00,19.40
10.20,0,0,A,STOP,,0,,,
12.73,0,13,B,REQUEST,1,,,2.00,29.20
27.60,6,6,A,STOP,,,0,,
```

| Column | REQUEST line | STOP line |
|---|---|---|
| `time` | call time | time the car arrived at the floor |
| `src`, `target` | as in the input | the stop floor (both) |
| `elevator` | assigned car (A, B, …) | car that stopped |
| `request_id` | running id of the request | — |
| `boarded` / `alighted` | — | request ids (space separated) |
| `wait_s` / `journey_s` | actual waiting time / call → arrival | — |

`output/metrics.json` summarises the run: mean, median, p95 and max of wait, ride and journey; total
journey time (the objective); prediction error; stops and distance per car; and, for ESP32 runs, the
round-trip and on-device latency.
