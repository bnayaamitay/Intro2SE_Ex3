# 5. Testing strategy (Task 9)

**Goal:** every claim the system makes must be checked automatically: contract conformance, physics,
predictions, twin exactness, C++ ↔ Python equivalence and algorithm quality. Every test is
**deterministic** (fixed seeds).

Run everything with `make test` (builds the C++ host binary, then runs `pytest`). `make coverage` adds a
line-coverage report. The suite runs in a few seconds; `make coverage` prints the current test count and line coverage of
`src/elevator_sim`.

## Test pyramid

| Level | File | What is verified |
|---|---|---|
| Contract | `test_contract.py` | the example config and our `building.json` pass the **JSON schema** and our parser, and round-trip losslessly; each of the **8 rules** is enforced; both `Floors` forms; extra/missing keys rejected; messages round-trip; `message_kind` |
| Unit: config | `test_config.py` | defaults (20 floors, E1–E4); unknown settings keys rejected; capacity limited by weight; invalid settings rejected; ≤ 16 cars |
| Unit: physics | `test_kinematics.py` | hand-computed trip times; overshoot = brake + return. **Property-based** (Hypothesis): the profile ends at rest on the target, never exceeds `v_max`, is continuous |
| Unit: allocation core | `test_planner.py` | nearest idle car; same destination grouped; an idle car used when grouping would slow everyone; **exact prediction** (open + board + close + travel + open) at std 0; capacity feasibility; a car never chosen for floors it does not serve; the faster car preferred for long trips; merging into an open door |
| Unit: car | `test_elevator.py` | `ElevatorState` at arrival / departure / idle with persons and load; contract `floor` while moving = last floor passed; door and dwell timings; random boarding follows N(mean, std) clipped at min; `initial_floor`; **left behind (weight) → calls again `<id>.r`**, everyone arrives; stops only at served floors |
| Formats, generator, traffic | `test_io_generator_traffic.py` | `requests.csv` round trip and every violation (header, order, duplicates, floors, src = dst); `output.csv` header, 3 rows per request and the STOP invariants (every PICKUP/DROPOFF has a STOP row with the same car, floor and time; no STOP before its ASSIGN); metrics from the CSV equal the simulator's; the input can be recovered from the output; generator determinism, seeds, presets, only servable requests, time windows; traffic pattern detection; parking spreads cars, follows demand and respects served floors |
| Integration | `test_simulation.py` | 4 algorithms: every request gets ASSIGN ≤ PICKUP ≤ DROPOFF at the right floors, sorted output; determinism; **the same random boarding time for every algorithm**; another seed gives other times; **zero twin corrections without randomness** (4 algorithms, heavy traffic); re-sync with random boarding; a building that orders stops differently; a basement + express-car building; parking |
| Cross-implementation | `test_native.py` | the **C++ twin and the Python twin make identical decisions, identical output events and the identical number of corrections** (4 algorithms; odd building with negative floors, floor subsets, mixed speeds and capacities; std 0 and 0.3; full day); protocol: PING, SETTINGS, config, Request→Response, ElevatorState (no reply), STATS, and every error path; device-side config validation |
| Hardware link | `test_native.py` | a full simulation over a real **TCP socket** to a fake ESP32 (socket server bridging to the host build) equals the local run; unreachable board → `ConnectionError` |
| System / CLI / GUI | `test_cli_gui.py` | `generate` → `simulate` → `score`; `validate` with a broken file; simulate and `esp` through the C++ build; benchmark report; `test_gui_connection.py` (subnet scan, CSV replay and the connect presenter with fakes, headless), `test_board_protocol.py` / `test_board_session.py` (WIFI commands, provisioner with a fake channel and clock, the single shared link against a one-client fake board, B2/B3), `test_wifi_ctl.py` (the firmware WiFi state machine as a host build with a fake radio, NVS and clock; host results, not hardware), `test_gui_link.py` (toolbar not clipped, Tk thread never blocks on a slow board, reconnect, wheel binding). **GUI smoke tests**: kiosk call 13 → 2 tracked until "arrived", background traffic, SVG snapshot, algorithm switch; a basement + express building with the correct reachable floors |
| Sensors | `test_sensors.py` | door obstruction (probability 1) delays journeys and is counted in `metrics.json`; vibration alarm fires only above the threshold; telemetry does not change the physics |
| Regression: quality | `test_simulation.py` (`slow`) | MCI's mean journey is at least 15% better than greedy, nearest car and round robin on heavy traffic (2 seeds) |

## Markers

* `slow`: benchmark-style regression tests (`pytest -m "not slow"` for the quick run).
* `native`: needs the C++ host build (built automatically by a session fixture).
* `gui`: needs a display (skipped automatically on headless CI).

## Testing against other teams

Because everything goes through the contract, the same tools check other teams' work:

* `python -m elevator_sim -b their_building.json validate` checks a building file.
* `python -m elevator_sim -b their_building.json simulate -r their_requests.csv` runs our allocator in
  their building.
* `python -m elevator_sim score their_output.csv` computes the contract metrics of any output file.

## On the real ESP32 (manual acceptance test)

1. Flash `firmware/esp32_dispatcher` and open the serial monitor. The board prints its IP.
2. `python -m elevator_sim esp --host <ip>`: check `PONG`, the config, one test call and the round trip.
3. `python -m elevator_sim simulate -r data/requests.csv -t tcp --host <ip> -o output/output_esp32.csv`
4. Compare with the local run: the files must be identical (`diff`). `challenge/metrics_esp32.json` is *not* this test: it is the host build of the firmware core, labelled `mci@host-firmware`. This is the same check that
   `test_native.py` performs automatically for the host build.
5. In the GUI, choose **Allocator → ESP32 over WiFi** and place kiosk calls; the LED blinks on each decision.
