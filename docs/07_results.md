# 7. Results and conclusions (Task 12)

## Setup

The building in [`config/building.json`](../config/building.json): 20 floors, 4 cars E1–E4
(13 persons / 1000 kg, 0.7 floors/s, 0.3 floors/s², doors 2.0 / 2.5 s, boarding time per person
N(1.0 s, 0.3 s) with a minimum of 0.4 s). Six traffic scenarios, each 1 hour long, 5 seeds each.
Every algorithm runs on the **same request lists with the same random boarding times**, and every
decision goes through the contract (`Request` → `Response`, `ElevatorState` reports). Full tables:
[benchmark_results.md](benchmark_results.md). To reproduce: `python -m elevator_sim benchmark`.

## Mean journey time (call → arrival), seconds; lower is better

| Scenario | ~calls/h | **MCI + parking (ours)** | MCI, no parking | Round robin | Nearest car | Greedy | Gain vs best baseline |
|---|---:|---:|---:|---:|---:|---:|---:|
| Full day (mixed) | 283 | **36.9** | 37.3 | 42.0 | 50.7 | 50.8 | −12% |
| Up-peak | 481 | **43.8** | 47.8 | 56.5 | 83.1 | 88.9 | −22% |
| Down-peak | 481 | **42.8** | 44.5 | 56.4 | 65.6 | 64.1 | −24% |
| Lunch | 363 | 35.7 | **34.7** | 44.3 | 41.1 | 41.5 | −13% |
| Inter-floor | 240 | 31.1 | **30.5** | 36.1 | 39.5 | 39.0 | −14% |
| Heavy | 713 | 47.2 | **46.8** | 77.9 | 65.8 | 66.8 | −28% |

The last column compares *MCI + parking* with the best baseline in that row.

Mean waiting time with MCI is **11–17 s** in every scenario, and the 95th percentile is 25–45 s,
against 38–91 s for the baselines.

## Conclusions

1. **Counting the delay to others is what matters.** Greedy and nearest car use the same exact
   insertion search as MCI. Still, MCI's journeys are 13–51% shorter than theirs and their
   95th-percentile waits are about 2–3 times longer, because they ignore the delay that a new stop causes to the people already assigned to the
   car. MCI minimises the *marginal* cost, the increase of everyone's journey time.
2. **The contract did not cost optimality.** The contract gives the allocator only the call and
   occasional reports. Our allocator keeps a digital twin of the building and plans exactly as if it
   had full information. Without random boarding the twin needs **zero corrections** (tested). With
   random boarding it re-syncs at every stop departure, and the results above already include that.
3. **Traffic learning helps when cars are idle.** Parking idle cars where demand is expected cuts
   journey time by 8% in up-peak and 4% in down-peak. In lunch, inter-floor and heavy traffic it costs
   0.4–1 s (1–3%), because parked cars are sometimes in the wrong place for the next random call. A
   building can switch it off in `settings.json`.
4. **Destination grouping comes for free.** Merging into an existing stop costs only the boarding
   time, so passengers going to the same floor share a car without a separate grouping rule. A
   different destination joins the group only when that is cheaper than sending a free car (tested).
5. **Predictions are trustworthy.** The time shown at the kiosk comes from the same model as the
   simulator. With no later calls and no randomness it is exact; later calls can insert stops before
   yours, so it is a lower bound under traffic (tested: never optimistic beyond rounding).
6. **The embedded implementation is equivalent.** The C++ twin and planner on the ESP32 make
   **identical decisions, produce identical output files and apply identical corrections** as Python,
   on the default building and on a building with basements, floor subsets and mixed cars, with and
   without random boarding. The simulation results above therefore carry over to the firmware core,
   which is the same code the board runs. This is shown on the PC host build and confirmed on a real ESP32-C6 board (see the challenge section).
   On the host build a decision takes a few microseconds.

## Four-elevator challenge (another team's building)

We also ran the building and morning request list we were given in [`challenge/`](../challenge/)
(`four-elevators.config.json`, `requests.morning.csv`, 48 requests). One run per algorithm, metrics in
`challenge/metrics_<name>.json`, contract output in `challenge/output_<name>.csv`; all 48 requests were
delivered by every algorithm. To reproduce: `python -m elevator_sim -b challenge/four-elevators.config.json
simulate -r challenge/requests.morning.csv -a <mci|greedy|nearest|round_robin> [--no-parking]`.

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Total journey (s) | Stops | Distance (floors) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 11.0 | 24.5 | 28.4 | 32.8 | 57.2 | 1575 | 78 | 711 |
| MCI, no parking | 10.6 | 24.2 | 26.6 | **32.1** | **51.0** | **1540** | 77 | 546 |
| Round robin | 15.6 | 36.5 | 60.5 | 36.9 | 60.9 | 1772 | 88 | 747 |
| Nearest car | 10.2 | 24.5 | 32.8 | 40.3 | 77.6 | 1935 | 74 | 539 |
| Greedy | **9.6** | 38.0 | 55.1 | 35.0 | 76.0 | 1682 | 78 | 549 |

* MCI without parking is the best on total journey time: 13% below round robin, 8% below greedy and 20%
  below nearest car. With parking MCI is still 11%, 6% and 19% below them.
* On this short morning list **parking costs 2.3%** (1575 s against 1540 s) and 30% more travel (711 against 546
  floors): with only 48 calls the learned pattern is thin, so parked cars are often in the wrong place.
  This matches the lunch, inter-floor and heavy rows above. A single run is an anecdote, not a benchmark.
* Greedy and nearest car have a mean wait as low as MCI's or lower, but their journeys are longer and their
  95th-percentile waits (38.0 s for greedy) are worse: they favour the new passenger over those already assigned.
* `challenge/metrics_esp32.json` (`mci@host-firmware`) is the host build of the firmware core. It makes the same
  decisions as Python (identical metrics and 84 twin corrections, like Python). Its round trip of about 0.04 ms is
  a pipe to a local process, **not** a WiFi link to a board.
* `challenge/metrics_esp32_board.json` (`mci@esp32`, output `challenge/output_esp32_board.csv`) is a **real run on an
  ESP32-C6 board** (`PONG SmartElevatorESP32 2.0.0`): the PC simulator sent every request over WiFi TCP and the board
  allocated it. All 48/48 requests were delivered. The board's allocation of every request is identical to the host
  build (`output_esp32.csv`) and to Python MCI (`output_mci.csv`): 0 differences out of 48. Measured WiFi round trip:
  average 58.13 ms, maximum 246.65 ms; on-device compute 1376 us per call on average; 84 twin corrections.

## Limitations and next steps

* **Hardware validation.** One real ESP32-C6 run exists (the four-elevator challenge, see above). It covers the
  challenge scenario only; other buildings and long soak runs were verified on the host build, not on the board.
* **Other teams' buildings.** If a building orders stops very differently, the twin is corrected at every
  report, so its predictions (not its validity) become less accurate. Our tests cover a "selfish" stop
  order; real cross-team runs are the next step.
* **Possible extensions:** re-sequencing an existing plan (not only inserting into it); sampling likely
  future calls from the learned traffic model (rollout); an energy term in the objective; smarter
  parking that is switched off automatically in random inter-floor traffic.
