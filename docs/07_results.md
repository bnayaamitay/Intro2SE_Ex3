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
   without random boarding. Every simulation result above therefore also holds for the microcontroller.
   On the PC host build a decision takes a few microseconds.

## Limitations and next steps

* **Hardware validation.** The firmware is verified through the host build and a TCP bridge. The
  real-board steps (flashing, latency over WiFi) are documented in `05_testing_strategy.md` §"On the
  real ESP32" and still need to be performed with the physical board.
* **Other teams' buildings.** If a building orders stops very differently, the twin is corrected at every
  report, so its predictions (not its validity) become less accurate. Our tests cover a "selfish" stop
  order; real cross-team runs are the next step.
* **Possible extensions:** re-sequencing an existing plan (not only inserting into it); sampling likely
  future calls from the learned traffic model (rollout); an energy term in the objective; smarter
  parking that is switched off automatically in random inter-floor traffic.
