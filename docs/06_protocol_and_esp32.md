# 6. PC ↔ ESP32 protocol and firmware (Task 11)

## Transport

* **WiFi TCP**, port `5005`. By default the ESP32 starts its own access point: SSID `SmartElevator-ESP32`,
  password `elevator123`, IP `192.168.4.1`. To join an existing network, copy
  `firmware/esp32_dispatcher/secrets.example.h` to `secrets.h` and set `WIFI_SSID` / `WIFI_PASSWORD`. After a board reset the router may refuse the first association, so the
  firmware retries up to 4 times (each attempt: disconnect, 1 s pause, up to 5 s wait, so about 6 s each and about 24 s in total) before falling back to the access point. This was run on a real
  ESP32-C6 in station mode: round trip over WiFi averaged 58.13 ms (max 246.65 ms), see `07_results.md`.
  The board prints its IP on the serial monitor.
* The same protocol also works over **USB serial** (115200 baud), which helps with debugging.
* For tests without hardware, `build/host_dispatcher` speaks the same protocol over stdin/stdout. It
  is built from the same C++ sources (`make native`).

## Messages: the class contract, one JSON object per line

The contract has no `type` field, so the board recognises a message by its keys, exactly like
`contract.message_kind()` in Python. Only `PING`, `SETTINGS` and `STATS` are outside the contract.

| PC → allocator | Reply |
|---|---|
| `PING` | `PONG SmartElevatorESP32 2.0.0` |
| `SETTINGS {…}` (optional, before the config) | `OK SETTINGS` |
| contract `SimulationConfig` `{"seed":…, "building":{…}}` | `OK CONFIG` |
| contract `Request` `{"request_id","time_s","src","dst"}` | contract `Response` `{"request_id","elevator_id"}` |
| contract `ElevatorState` `{"elevator_id","time_s","floor","queue",…}` | *(no reply)* |
| `STATS` | `STATS requests=… states=… corrections=… errors=… avg_us=… max_us=…` |
| anything invalid | `ERR <reason>` (for an `ElevatorState`, only counted in `errors`) |

`SETTINGS` carries the project parameters that the contract does not define: `algorithm`
(`mci`, `greedy`, `nearest`, `round_robin`), the objective weights, `monotone_ride`, the parking
parameters and `mean_weight_kg` (used to limit capacity by weight).

The board validates the config like Python does: unknown keys, duplicate ids, car floors outside the
building, an `initial_floor` the car does not serve, and `min > mean` boarding are all rejected. A
`Request` that no car can serve gets `ERR no elevator serves a->b`.

Example session (`>` PC, `<` board):

```
> PING
< PONG SmartElevatorESP32 2.0.0
> SETTINGS {"algorithm":"mci","wait_weight":1.0,"ride_weight":1.0,"fairness_threshold_s":60.0,"fairness_weight":0.05,"route_end_weight":0.5,"monotone_ride":false,"parking":true,"idle_delay_s":3.0,"demand_window_s":600.0,"lobby_prior_weight":1.0,"mean_weight_kg":75.0}
< OK SETTINGS
> {"seed":42,"building":{"name":"Ariel Tower","floors":{"min":0,"max":19},"elevators":[…]}}
< OK CONFIG
> {"request_id":"R0001","time_s":3.1,"src":0,"dst":7}
< {"request_id":"R0001","elevator_id":"E1"}
> {"elevator_id":"E1","time_s":3.1,"floor":0,"queue":[0,7],"persons":0,"load_kg":0.0}
> {"elevator_id":"E1","time_s":8.6,"floor":0,"queue":[7],"persons":1,"load_kg":81.2}
> STATS
< STATS requests=1 states=2 corrections=0 errors=0 avg_us=3 max_us=3
```

Here the departure report at 8.6 s matches the twin exactly (doors open 2.0 s + one person boarding
1.0 s + doors close 2.5 s, from 3.1 s), so no correction was needed. Had the person needed 1.4 s to
board, the report would have said 9.0 s and the twin would have been re-timed (`corrections=1`).

## The digital twin on the board

The board answers from its own model of the building (`src/twin.cpp`), a line-by-line port of
`TwinAllocator` + `Simulation(twin=True)`:

1. On a `Request`: advance the twin to `time_s`, register the person, evaluate every car with MCI
   (`planner.cpp`), insert the person into the chosen car the way the building's car controller
   would, and reply.
2. On an `ElevatorState`: advance the twin, then **reconcile**. If the report shows the car left a stop
   (or became idle) at a different time than the twin assumed, which happens because boarding times are
   random, the twin's stop is closed and the car re-timed. If the reported `queue` differs from the
   twin's stops, the twin is re-ordered to it. People whose stop disappeared are treated as already
   picked up or delivered.

The ESP32 keeps working if a report is lost: the next report corrects the twin. After a board reset,
the PC sends `SETTINGS` and the config again.

## Firmware structure (`firmware/esp32_dispatcher/`)

| File | Role |
|---|---|
| `esp32_dispatcher.ino` | WiFi AP/STA setup, TCP server, serial console, LED feedback, periodic stats |
| `src/planner.h/.cpp` | Kinematics plus the MCI insertion search. Per-car parameters and served floors |
| `src/twin.h/.cpp` | Digital twin: motion profiles, car state machine, parking, reconcile |
| `src/json.h/.cpp` | Small heap-free JSON reader (fixed node pool) |
| `src/protocol.h/.cpp` | Message recognition, validation, replies (`ProtocolHandler`) |
| `secrets.example.h` | WiFi credentials template |
| `../platformio.ini` | PlatformIO build as an alternative to the Arduino IDE: `pio run -e esp32dev -t upload` (classic ESP32) or `pio run -e esp32c6 -t upload` (ESP32-C6) |

Everything is portable C++ (compiles as C++11 and later) with fixed arrays (16 cars, 128 live passengers (twin and planner world), 256 stop slots, 256 traffic events,
512 JSON nodes, 64 stops per plan, 128 floors). Floating-point operations are written in the same order as in Python and compiled with
`-ffp-contract=off`, so both twins stay bit-for-bit equal.

### Flashing with the Arduino IDE
1. Install the "esp32 by Espressif" board package and select *ESP32 Dev Module*.
2. Open `firmware/esp32_dispatcher/esp32_dispatcher.ino` and upload it.
3. Open the serial monitor (115200). You should see `[wifi] AP "SmartElevator-ESP32" IP 192.168.4.1 port 5005`.
4. Connect the PC to that WiFi and run `python -m elevator_sim esp` (uses `config/settings.json → remote.host`).

### Memory and timing budget
* Static RAM (about 58 KB, was about 131 KB): `ProtocolHandler` ~52 KB (twin ~35 KB incl. the 10 KB planner
  world, JSON pool 512 x 32 B = 16 KB) plus one shared 6 KB line buffer (TCP client, or USB serial when no
  client is connected). The first build overflowed the ESP32 `dram0_0_seg` by 56 KB, because the WiFi stack
  already claims most of the static DRAM. `static_assert`s in `twin.h` and `protocol.h` guard these sizes.
* Overflow is handled safely: a 129th simultaneous passenger gets `ERR capacity full (128 passengers)`
  (nothing is overwritten), a config with more than 512 JSON nodes gets `ERR too many JSON nodes` (a 16-car
  config fits when each car lists up to ~18 floors; use `{"min","max"}` ranges for more), and a line over
  6 KB gets `ERR line too long`.
  Peak use in the repo's scenarios: 18 live passengers, 125 traffic events, 20 stop slots.
* Work per call: `O(K·n³)` with `n` ≈ 5–15 stops. On the PC host build a decision takes 3–20 µs (measured).
  ESP32 doubles are software-emulated, so we estimate roughly 1–20 ms per decision (not measured on a board), far below what a person
  at a kiosk notices.
