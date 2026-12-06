# 5. Testing strategy (Task 9)

**Goal:** every claim the system makes must be checked automatically. That includes physics,
predictions, the C++ ↔ Python equivalence and algorithm quality. Every test is **deterministic**:
fixed seeds and no random door obstructions, unless a test exists to check obstructions.

Run everything with `make test` (builds the C++ host binary, then runs `pytest`). `make coverage` adds a
line-coverage report. The current result is **159 tests, 95% line coverage** of `src/elevator_sim`.

## Test pyramid

| Level | File | What is verified |
|---|---|---|
| Unit: config | `test_config.py` | the default JSON loads; dict round-trip; every invalid value and every unknown key is rejected with a clear message |
| Unit: physics | `test_kinematics.py` | hand-computed trip times (triangular/trapezoidal); overshoot = brake + return. **Property-based** (Hypothesis, 300 random states): the profile ends at rest exactly on the target, never exceeds `v_max`, is continuous, and its path length is ≥ the displacement |
| Unit: generator | `test_generator.py` | determinism per seed; valid floors and `src ≠ target`; sorted output; Poisson rate within ±7% of expectation; up-peak mix ≈ 85%; floor weights respected; every preset; degenerate 2-floor building |
| Unit: car state machine | `test_elevator.py` | **exact timings** against hand calculation (single trip = 18.0 s); dwell extension for a late boarder; doors re-opening during closing (wait = 0.8 s); capacity; odometer; sensors; door obstruction adds exactly its delay |
| Unit: allocation core | `test_planner.py` | nearest idle car chosen; same-floor callers grouped into one car; capacity and `monotone_ride` feasibility; malformed plans rejected; **prediction exactness**: after the last call, every predicted arrival equals the simulated arrival to 1e-6 s (4 scenarios); each passenger boards and alights only on its assigned car, at its own floors |
| Unit: formats | `test_io.py`, `test_protocol.py` | CSV round-trip; malformed rows rejected with line numbers; the allocation output re-parses to exactly the input request list; one STOP row per executed stop; the protocol encodes 16 CFG fields; floats are bit-exact via `repr`; error replies are detected |
| Integration | `test_simulation.py` | 4 algorithms × 5 traffic presets: everyone delivered; `τ ≤ B ≤ A`; journey ≥ physical lower bound; load ∈ [0, Q] at all times; board/alight counts match. **Property-based**: 40 random request lists × random algorithm, `monotone_ride` and parking keep the same invariants; determinism; interactive `call_now`; events emitted |
| Cross-implementation | `test_native_parity.py` | the **C++ firmware core and the Python reference produce identical car choices and identical boarding/arrival times** for 4 algorithms × 5 scenarios (with and without `monotone_ride`). Malformed protocol input → `ERR` (no crash) |
| Hardware link | `test_remote_tcp.py` | full simulation over a real TCP socket against a fake ESP32 (a socket server bridging to the C++ host build). Its results equal local Python. Unreachable board → `ConnectionError` |
| System / CLI / GUI | `test_cli_traffic_gui.py` | `generate` → `simulate` → files; simulate through the C++ build; CLI error handling; benchmark report; traffic pattern detection; parking behaviour. **GUI smoke test**: kiosk call 13→2 is tracked until "arrived", then background traffic runs |
| Regression: quality | `test_algorithms.py` (`slow`) | MCI's mean journey beats greedy, nearest-car and round-robin on all 6 presets (3 seeds each); parking reduces waiting in up-peak; the fairness term does not increase the worst wait |

## Markers

* `slow`: benchmark-style regression tests (`pytest -m "not slow"` for a quick run of about 10 s).
* `native`: needs the C++ host build (built automatically by a session fixture).
* `gui`: needs a display (skipped automatically on headless CI).

## On the real ESP32 (manual acceptance test)

1. Flash `firmware/esp32_dispatcher` and open the serial monitor. The board prints its IP.
2. `python -m elevator_sim esp --host <ip>`: check `PONG`, one test call, and the round-trip latency.
3. `python -m elevator_sim simulate -r data/requests.csv -t tcp --host <ip> -o output/allocation_esp32.csv`
4. Compare it with the local run: the `elevator` column must be identical (`diff` the CSVs). This is the
   same check that `test_native_parity.py` performs automatically for the host build.
5. In the GUI, choose **Allocator → ESP32 over WiFi** and place kiosk calls; the LED blinks on each decision.
