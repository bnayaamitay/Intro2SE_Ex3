# 6. PC ↔ ESP32 protocol and firmware (Task 11)

## Transport

* **WiFi TCP**, port `5005`. The board always runs its own **access point** (SSID `SmartElevator-ESP32`, password
  `elevator123`, IP `192.168.4.1`), started at power-up and never switched off. It can **also** join another network
  at the same time (AP+STA; reachable there by IP or as `smartelevator.local`). There are therefore two ways in:
  join the board's own WiFi (direct), or put the computer and the board on the same network.
* **The board stores no networks.** After a power cycle it has only its own WiFi and never joins by itself. Networks
  saved by older firmware (NVS namespace `wifi` and the WiFi driver's own flash) are erased once at the first start;
  `WIFI_SSID` in a local `secrets.h` is no longer read. A join tries up to 4 times (each: disconnect, 1 s pause, up
  to 5 s wait, about 24 s in total) without blocking the main loop, then gives up. If an established link is lost
  the board re-joins once, then stays on its own WiFi only.
* Power makes no difference: a wall charger and the computer's USB port behave the same, and the USB cable is never
  needed for setup or running.
* The single radio follows the other network's channel, so clients of the board's hotspot can drop for a moment
  while it joins. The recorded run in `challenge/` used firmware 2.0.0 on a real ESP32-C6 in station mode (round trip over WiFi
  58.13 ms on average, 246.65 ms at most, see [`07_results.md`](07_results.md#76-four-elevator-challenge-another-teams-building)). The automatic
  tests of the hotspot use a host build, not hardware.
* The same protocol also works over **USB serial** (115200 baud). While a TCP client is connected, the serial
  port accepts only `PING`, `STATS` and `WIFI*` (everything else gets `ERR busy`).
* **One TCP client at a time.** A second connection gets `ERR busy` and is closed, unless the first one has been
  silent for 8 s (half-open peer after a WiFi loss), in which case it is replaced. The simulator keeps one
  link (`BoardSession`), pings every 2 s when idle, and never opens a second connection while it is connected.
* For tests without hardware, `build/host_dispatcher` speaks the same protocol over stdin/stdout. It
  is built from the same C++ sources (`make native`).

## WiFi setup commands (outside the contract)

The same text lines work over USB serial and TCP. Errors are always `ERR <code> [detail]`; codes: `busy`,
`bad-cmd`, `bad-json`, `bad-ssid`, `bad-pass`, `scan-failed`, `line-too-long` (the PC adds `join-failed` when a join does not succeed).

| Command | Reply | Notes |
|---|---|---|
| `WIFI?` | `WIFI {"mode":"sta\|ap","state":"idle\|joining\|failed","ssid":"..","ip":"..","rssi":-55,"saved":false,"host":"smartelevator.local"}` | no side effects; `mode` is `sta` while joining or joined (then `ip` is the address on that network), else `ap` (then `ip` is the hotspot address, `192.168.4.1`); `saved` is always `false` |
| `WIFI SET {"ssid":"..","pass":".."}` | `OK WIFI JOINING`, `ERR bad-ssid` (0 or over 32 bytes), `ERR bad-pass` (not empty and not 8..63 bytes), `ERR bad-json`, `ERR busy` (already joining) | asynchronous; nothing is stored; after a failed join the state is `failed` and the board is on its own WiFi only |
| `WIFI AP` | `OK WIFI AP 192.168.4.1` | leaves the joined network about 200 ms later (the hotspot is on anyway) |
| `WIFI CLEAR` | `OK WIFI CLEARED` | accepted for compatibility; there is nothing to erase |
| `WIFI SCAN` | `WIFI SCAN [{"ssid":"..","rssi":-48,"ch":6,"auth":"wpa2"},...]`, `ERR busy`, `ERR scan-failed` | the networks the **board** sees, one line; see below |

SSID and password travel as JSON strings (spaces, quotes and unicode are safe). The PC polls `WIFI?` every second for
up to 30 s after `WIFI SET`. If the TCP link on the hotspot drops meanwhile, it reopens `192.168.4.1` and keeps
asking; a dropped link is never read as "joined". Once the board reports its new address the PC looks for it there
(that address, `smartelevator.local`, /24 scan), never at `192.168.4.1`. A network that uses `192.168.4.x` itself
clashes with the hotspot and is reported as such (use the direct way).

**`WIFI SCAN`** is asynchronous: the firmware starts the radio scan (about 2-4 s, stopped and given up after 8 s with
`ERR scan-failed`), keeps pumping serial/TCP and `loop()`, and writes the reply line to whoever asked when the scan is
done (the PC waits up to 12 s). The hotspot stays up (the radio already runs AP+STA; a TCP client on the hotspot may
see a short stall while the radio visits the other channels). While a scan runs, `WIFI SCAN`, `WIFI SET` and `WIFI AP`
answer `ERR busy`; a scan is also refused while a join the user started is under way. The re-join the board starts by
itself after a link loss is different: any `WIFI SET`, `SCAN` or `AP` cancels it, so a user command is never answered
`ERR busy` because of it.
**USB note (macOS):** opening the serial port reboots the ESP32-C6 even with DTR/RTS low. The ROM prints a banner
(`ESP-ROM:...`, `Build:...`, `rst:...`, `SPIWP`, `mode:`, `load:`, `entry`), then the firmware logs `[boot] ... ready`.
`SerialChannel` waits up to 4 s for that line, then accepts only replies that start with `PONG`, `OK`, `ERR`, `WIFI`,
`STATS` or `{`; the window opens one USB link and reuses it, so the board reboots once, not per action. On `ERR busy`
a scan is retried a few times ("board is busy, retrying…"). The list has one entry per SSID (the strongest), sorted by `rssi`, at most 20
entries, cut so the line stays under 1.8 KB (never in the middle of an entry); hidden networks (empty SSID) and names
that are not valid UTF-8 are skipped. SSIDs are raw UTF-8 (Hebrew works, up to 32 bytes) with `"`, `\` and control
characters JSON-escaped. `auth` is one of `open`, `wpa`, `wpa2`, `wpa3`, `wpa2-wpa3`, `enterprise`, `other`.
Limits: the ESP32-C6 scans 2.4 GHz only (a 5 GHz-only network never appears); open campus networks with a login page
or client isolation do not work with the board, use a phone hotspot (iPhone: enable *Maximize Compatibility*);
`enterprise` (WPA-Enterprise, needs a username) cannot be joined, so the GUI greys it out.

### How to give the board a network (from the simulator, **Connect to ESP32…**)

1. **Direct:** join `SmartElevator-ESP32` / `elevator123` from the computer (menu, or *Join it for me* on macOS,
   after a warning that you lose internet meanwhile) and connect to `192.168.4.1`.
2. **Same Wi-Fi:** while connected to the board, press *Scan*, pick a network from the list the board sees (signal
   bars, lock icon; open networks need no password, enterprise ones are greyed out), type the password (*Show*
   reveals it) and press *Connect board to this Wi-Fi*. *Other network…* is for hidden names only. Put the computer
   on that network and press *Find boards*. *Make the board leave the other Wi-Fi* undoes it.
3. **USB (optional fallback):** the same commands over the cable.

The firmware logic (`src/wifi_ctl.cpp`, behind a small hardware interface) is tested as a host build
(`build/wifi_sim`, `tests/test_wifi_ctl.py`) with a fake radio, flash and clock; those are host results, not hardware results.

## Messages: the class contract, one JSON object per line

The contract has no `type` field, so the board recognises a message by its keys, exactly like
`contract.message_kind()` in Python. Only `PING`, `SETTINGS`, `STATS`, `EXPLAIN` and `SCORES` are outside the contract.

| PC → allocator | Reply |
|---|---|
| `PING` | `PONG SmartElevatorESP32 2.1.0` |
| `SETTINGS {…}` (optional, before the config) | `OK SETTINGS` |
| contract `SimulationConfig` `{"seed":…, "building":{…}}` | `OK CONFIG` |
| contract `Request` `{"request_id","time_s","src","dst"}` | contract `Response` `{"request_id","elevator_id"}` |
| contract `ElevatorState` `{"elevator_id","time_s","floor","queue",…}` | *(never a reply, also when it is wrong)* |
| `STATS` | `STATS requests=… states=… corrections=… errors=… avg_us=… max_us=… park_avg_us=… park_max_us=…` |
| `EXPLAIN 1` / `EXPLAIN 0` | `OK EXPLAIN` |
| `SCORES` | `SCORES {…}` or `ERR no scores` |
| anything else that is invalid | `ERR <reason>`, followed by ` request_id=<id>` if the message had one |

`SETTINGS` carries the project parameters that the contract does not define: `algorithm`
(`mci`, `greedy`, `nearest`, `round_robin`), the objective weights, `monotone_ride`, the parking
parameters and `mean_weight_kg` (used to limit capacity by weight). Version 2.1.0 added five keys: `route_end_load_weight`,
`uniform_prior_weight`, `unavailable_prob`, `busy_weight` and `min_gain_s`.

### Reply rules

* **A state report never gets a reply.** A wrong, too long or early report is only counted in `errors`. Every other line gets exactly
  one reply. So a bad report can never shift the following replies by one line.
* **Errors name their request:** `ERR no elevator serves 0->99 request_id=R0002`. The PC skips replies that belong to another message.
* **A repeated `request_id`** (one of the last 256) gets the same car again and adds no passenger. The PC can safely ask again.
* **The answer is sent first.** After a `Response` the board decides where the idle cars should wait, before it reads the next line.

`STATS` reports the two times separately. `avg_us` / `max_us` is the time to answer a `Request`; `park_avg_us` / `park_max_us` is the
parking work after it. Averages are per request and rounded down to whole microseconds.

### Old firmware

The program needs firmware **2.1.0** or newer, because older versions have the old algorithm and refuse the new settings. If a board
answers `PONG` with an older version, the command line, the 3D page and the classic window say that the board must be flashed again:
connect it with the USB cable and run `pio run -d firmware -e esp32c6 -t upload`.

### Per-car values of a decision (for a display)

Off by default, and `SETTINGS` turns it off again. After `EXPLAIN 1` the board keeps what each car would have cost
for the last `Request` (values the decision computes anyway), and `SCORES` returns them:

```
SCORES {"request_id":"R0001","mode":"mci","cars":[["E1",14.2,14.2,9.5,31.0],["E2",null,null,null,null]]}
```

Each entry is `[id, score, marginal cost, predicted pickup time, predicted arrival time]`; `null` means the car
cannot take the call or was not considered (round robin). The PC asks only when something displays the values, after
the `Response` has been timed, so the decision and `avg_us` are unaffected. Firmware without these commands answers
`ERR`, and the PC then reports the chosen car only. Python's `Allocator.decision_sink` delivers the same record from
the Python twin, the host build and the board.

The board validates the config like Python does: unknown keys, duplicate ids, car floors outside the
building, an `initial_floor` the car does not serve, and `min > mean` boarding are all rejected. A
`Request` that no car can serve gets `ERR no elevator serves a->b`.

Example session with the host build (`>` PC, `<` allocator; the config is shortened):

```
> PING
< PONG SmartElevatorESP32 2.1.0
> SETTINGS {"algorithm":"mci","wait_weight":1.0,"ride_weight":1.0,"fairness_threshold_s":60.0,"fairness_weight":0.05,"route_end_weight":0.1,"route_end_load_weight":0.2,"monotone_ride":false,"parking":true,"idle_delay_s":0.0,"demand_window_s":600.0,"lobby_prior_weight":1.0,"uniform_prior_weight":0.2,"unavailable_prob":0.3,"busy_weight":0.5,"min_gain_s":0.2,"mean_weight_kg":75.0}
< OK SETTINGS
> {"seed":42,"building":{"name":"Ariel Tower","floors":{"min":0,"max":19},"elevators":[…]}}
< OK CONFIG
> {"request_id":"R0001","time_s":3.1,"src":0,"dst":7}
< {"request_id":"R0001","elevator_id":"E1"}
> {"elevator_id":"E1","time_s":3.1,"floor":0,"queue":[0,7],"persons":0,"load_kg":0.0}
> {"elevator_id":"E1","time_s":8.6,"floor":0,"queue":[7],"persons":1,"load_kg":81.2}
> STATS
< STATS requests=1 states=2 corrections=0 errors=0 avg_us=2 max_us=2 park_avg_us=8 park_max_us=8
> {"request_id":"R0002","time_s":9,"src":0,"dst":99}
< ERR no elevator serves 0->99 request_id=R0002
```

The times in this `STATS` line were measured on a PC. The departure report at 8.6 s matches the twin exactly (doors open 2.0 s +
one person boarding 1.0 s + doors close 2.5 s, from 3.1 s), so no correction was needed. Had the person needed 1.4 s to
board, the report would have said 9.0 s and the twin would have been re-timed (`corrections=1`).

## The digital twin on the board

The board answers from its own model of the building (`src/twin.cpp`, `src/sync.cpp`), a line-by-line port of
`TwinAllocator`, `TwinSync` and `Simulation(twin=True)`:

1. On a `Request`: advance the twin to `time_s`, register the person, evaluate every car with MCI
   (`planner.cpp`), insert the person into the chosen car the way the building's car controller
   would, and reply. Then decide where the free cars wait (`traffic.cpp`).
2. On an `ElevatorState`: advance the twin, then **reconcile**. If the report shows the car left a stop
   (or became idle) at a different time than the twin assumed, which happens because boarding times are
   random, the twin's stop is closed and the car re-timed. If the reported `queue` differs from the
   twin's stops, the twin is re-ordered to it. People whose stop disappeared are treated as already
   picked up or delivered. The `floor` of every report is used, also when the queue is empty (firmware 2.0.0 ignored it then).

The ESP32 keeps working if reports are lost, late or repeated: the next report corrects the twin, and a car that stops reporting gets
no calls for a while ([details](04_allocation_algorithm.md#running-behind-the-class-contract-the-digital-twin)). After a board reset,
the PC sends `SETTINGS` and the config again.

## Losing the link in the web interface

The board's twin lives in RAM and follows the run message by message. While the board decides, the PC keeps the
messages it sent (configuration, requests, state reports). If the link drops, the run pauses. **Reconnect** opens a new
connection and replays them to the board; **Continue with Python** replays them into a Python twin. Either way the next
decision is made from the same state, so the output equals an uninterrupted run (tested against a fake board, not yet
on hardware). A replay sends one line per message, so it takes longer the longer the run was.

## Firmware structure (`firmware/esp32_dispatcher/`)

| File | Role |
|---|---|
| `esp32_dispatcher.ino` | hardware glue: WiFi/NVS/mDNS interface for `WifiCtl`, TCP server (one client), serial console, LED feedback, periodic stats |
| `src/wifi_ctl.h/.cpp` | always-on hotspot, non-blocking join state machine, `WIFI*` commands (hardware-independent) |
| `src/planner.h/.cpp` | Kinematics plus the MCI insertion search. Per-car parameters and served floors |
| `src/traffic.h/.cpp` | Recent demand and the parking decision (integer arithmetic) |
| `src/twin.h/.cpp` | Digital twin: motion profiles, car state machine, answering a request |
| `src/sync.cpp` | Correcting the twin from state reports, silent cars, buildings that do not park |
| `src/json.h/.cpp` | Small heap-free JSON reader (fixed node pool) |
| `src/protocol.h/.cpp` | Message recognition, validation, replies (`ProtocolHandler`) |
| `../platformio.ini` | PlatformIO build as an alternative to the Arduino IDE: `pio run -e esp32dev -t upload` (classic ESP32) or `pio run -e esp32c6 -t upload` (ESP32-C6) |

Everything is portable C++ (compiles as C++11 and later) with fixed arrays: 16 cars, 128 live passengers, 320 stops for all cars
together, 512 calls in the demand window, 512 JSON nodes, 128 floors. Floating-point operations are written in the same order as in Python and compiled with
`-ffp-contract=off`, so that both twins stay equal.

### Flashing with the Arduino IDE
1. Install the "esp32 by Espressif" board package and select *ESP32 Dev Module*.
2. Open `firmware/esp32_dispatcher/esp32_dispatcher.ino` and upload it.
3. Open the serial monitor (115200). The board starts its own WiFi `SmartElevator-ESP32`.
4. Run `python -m elevator_sim gui` and click the status pill: connect directly to the board's WiFi, or have the board
   join your network (`gui --classic` offers the same in its **Connect to ESP32…** window). Or join the board's WiFi and run `python -m elevator_sim esp` (uses `config/settings.json → remote.host`).

### Memory and timing budget
* Static RAM: 120148 bytes of 327680 (36.7%) in the `esp32c6` build of 2.1.0, WiFi stack included; flash 1138461 bytes of 1310720 (86.9%).
  Of the RAM, `ProtocolHandler` (JSON pool, twin and demand window) takes 53472 bytes, the working memory of the search 8008 bytes and the shared
  line buffer 6144 bytes. The first build of all overflowed the ESP32 `dram0_0_seg` by 56 KB, because the WiFi stack
  already claims most of the static DRAM. `static_assert`s in `protocol.h` guard these sizes.
* Overflow is handled safely. With 128 people in the table a further call still gets a valid car (the one that finishes its
  plan first), but the twin does not follow that person. A report that does not fit into the stop table is ignored and counted. A config with more than
  512 JSON nodes gets `ERR too many JSON nodes` (a 16-car
  config fits when each car lists up to ~18 floors; use `{"min","max"}` ranges for more), and a line over
  6 KB gets `ERR line-too-long`.
  Peak use in the benchmark (5 seeds) and the challenge: 21 live passengers, 140 calls in the window, 24 stops, 8 of them in one car.
* Work per call: `O(K·n²)` for the answer, then `O(F²)` for each free car (at most 8) to decide where it waits.
* **Time on a real board:** firmware **2.0.0** (the older algorithm) needed 1376 µs, about 1.38 ms, per call on average on an ESP32-C6
  (`challenge/metrics_esp32_board.json`), far below what a person at a kiosk notices. **Firmware 2.1.0 has not been timed on a board yet.**
* **Time on the PC (host build), not comparable with the board:** 2.1.0 needs 0–1 µs for an answer and 0–2 µs for the parking after it, on
  average ([all timings](07_results.md#75-computing-time)).
