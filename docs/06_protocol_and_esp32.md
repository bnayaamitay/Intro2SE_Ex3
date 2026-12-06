# 6. PC ↔ ESP32 protocol and firmware (Task 11)

## Transport

* **WiFi TCP**, port `5005`. By default the ESP32 starts its own access point: SSID `SmartElevator-ESP32`,
  password `elevator123`, IP `192.168.4.1`. To join an existing network, copy
  `firmware/esp32_dispatcher/secrets.example.h` to `secrets.h` and set `WIFI_SSID` / `WIFI_PASSWORD`.
  The board prints its IP on the serial monitor.
* The same protocol also works over **USB serial** (115200 baud), which helps with debugging.
* For tests without hardware, `build/host_dispatcher` speaks the same protocol over stdin/stdout. It
  is built from the same C++ sources (`make native`).

## Messages (ASCII, one line each, `\n`-terminated)

| PC → dispatcher | Reply |
|---|---|
| `PING` | `PONG SmartElevatorESP32 1.0.0` |
| `CFG h vmax acc t_open t_close t_board t_alight min_dwell capacity w_wait w_ride fair_thr fair_w w_route_end monotone mode` | `OK CFG` |
| `REQ seq now pid onlyCar <pax table> <cars>` | `ASSIGN seq car pidx pmerge didx dmerge score marginal board arrival evals micros` |
| `STATS` | `STATS requests errors avg_us max_us` |
| anything invalid | `ERR seq reason` |

`mode`: 0 = MCI (marginal), 1 = greedy (selfish), 2 = nearest (wait only). `onlyCar` ≥ 0 restricts
the search (round robin), and −1 means all cars.

**Passenger table**: `N` followed by `N × (pid treq src dst tboard)`, where `tboard = -1` while waiting.

**Cars**: `K` followed by, for each car,
`id phase floor x v phase_start phase_end Nonboard pid… Nstops [floor Npick pid… Ndrop pid…]…`,
where `phase` is 0 IDLE, 1 MOVING, 2 DOOR_OPENING, 3 DWELL, 4 DOOR_CLOSING.

**Reply**: the chosen car, and where to insert the pickup (`pidx`, merge into an existing stop if
`pmerge = 1`, otherwise a new stop at that index) and the drop-off (`didx`/`dmerge`, an index into the
plan *after* the pickup insertion). It also carries the predicted boarding and arrival times, the
number of plan evaluations, and the on-device compute time in µs.

Example (one idle car at floor 0, a call 0 → 5 at t = 0):

```
> CFG 3.5 2.5 1.0 2.0 2.5 1.0 1.0 2.0 13 1.0 1.0 60.0 0.05 0.5 0 0
< OK CFG
> REQ 1 0.0 0 -1 1 0 0.0 0 5 -1 1 0 0 0 0.0 0.0 0.0 1e300 0 0
< ASSIGN 1 0 0 0 1 0 29.25 29.25 2 18 2 1
```

## Why a stateless snapshot per request?

The ESP32 holds no copy of the building that could drift out of sync with the simulator. A dropped
WiFi connection loses nothing, a board reset needs only a new `CFG`, and the reply is a pure function
of the message. That function is tested bit-for-bit against Python. Floats are sent with Python's
`repr`, so the firmware sees the exact same doubles.

## Firmware structure (`firmware/esp32_dispatcher/`)

| File | Role |
|---|---|
| `esp32_dispatcher.ino` | WiFi AP/STA setup, TCP server, serial console, LED feedback, periodic stats |
| `src/planner.h/.cpp` | Kinematics plus the MCI allocation. Portable C++17, no heap (fixed arrays: 16 cars, 512 passengers, 64 stops per plan) |
| `src/protocol.h/.cpp` | Line parser/formatter (`ProtocolHandler`) |
| `secrets.example.h` | WiFi credentials template |
| `../platformio.ini` | PlatformIO build (`pio run -t upload`) as an alternative to the Arduino IDE |

### Flashing with the Arduino IDE
1. Install the "esp32 by Espressif" board package and select *ESP32 Dev Module*.
2. Open `firmware/esp32_dispatcher/esp32_dispatcher.ino` and upload it.
3. Open the serial monitor (115200). You should see `[wifi] AP "SmartElevator-ESP32" IP 192.168.4.1 port 5005`.
4. Connect the PC to that WiFi and run `python -m elevator_sim esp` (uses `config/simulation.json → remote.host`).

### Memory and timing budget
* Static RAM ≈ 45 KB for the world model + 2 × 32 KB line buffers, which fits easily in the ESP32's ~320 KB DRAM.
* Work per call: `O(K·n³)` with `n` ≈ 5–15 stops, i.e. a few thousand plan evaluations in the worst
  case. ESP32 doubles are software-emulated, so expect roughly 1–20 ms per decision. That is far below
  what a human at a kiosk notices, and it is reported back in the `micros` field for every request.
