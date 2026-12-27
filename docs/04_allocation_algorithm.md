# 4. The allocation method: Marginal-Cost Insertion (MCI) (Task 5)

This page describes version 2 of the method (firmware 2.1.0). Its results are in [`07_results.md`](07_results.md).

## Idea

Each car owns an ordered **stop plan**. When a destination call `(s, d)` arrives, we try the
ways of inserting "pick up at `s`" and "drop off at `d`" into *every* car's plan. For each way we compute, with the exact
motion and door model, how much the total cost of that car's passengers would grow. The smallest growth
wins, and the passenger is told the car's id (E1, E2, …) immediately. The answer is final.

Because the cost includes the **delay for passengers already assigned**, MCI avoids the classic
failure of "nearest car" and greedy methods. Those methods keep adding stops to one car and delay the
people already riding in it. In up-peak traffic the longest wait of a run is 137 s on average with greedy and 54 s with MCI
([benchmark](benchmark_results.md), 5 seeds).

The method has four parts:

| Part | What it does | Code (`src/elevator_sim/`) |
|---|---|---|
| Insertion search | finds the cheapest car and the position in its plan | `dispatch/planner.py` |
| Look-ahead | makes long routes more expensive when many calls arrive | `simulator.py`, `look_ahead_weight` |
| Parking | sends idle cars to where the next call can be reached quickly | `dispatch/traffic.py` |
| Digital twin | knows the state of the building from the contract's reports | `dispatch/allocator.py`, `dispatch/sync.py` |

The same method runs in C++ on the ESP32 (`firmware/esp32_dispatcher/src/`).

## The cost

For a car `e` with a plan, over all its passengers `p`:

```
C_e = Σ_p [ w_w·W_p + w_r·R_p + λ·max(0, W_p − W_max)² ]  +  μ·T_end(e)
```

`W` is waiting time, `R` riding time and `T_end` the time until the car has finished its plan. With `w_w = w_r = 1` the first
two terms are the assignment's objective, the total journey time. The third term (`λ = 0.05`, `W_max = 60 s`) protects people who
have waited long. The last term is the look-ahead.

### Look-ahead: `μ` grows with the load

A busy car cannot serve the next call. We do not know that call yet, so we charge `μ` for each second of route:

```
μ = 0.1 + 0.2 · (calls per minute) / (number of cars)
```

The call rate comes from the last 10 minutes. In quiet traffic `μ` is small and the current passengers count most. In busy
traffic cars are scarce and short routes win. For example, 8 calls per minute and 4 cars give `μ = 0.5`, the constant that version 1
used all the time.

## Insertion search

```
assign(call p = (s, d), state of the building from the digital twin):
    best ← none
    for car in cars that serve s and d and still report:        # K cars
        one forward pass over the plan: arrival and departure time of each stop, load after each stop,
                                        and the cost per second of delaying the stops from k on
        for each pickup position i (join a stop at floor s, or a new stop):          # the last 24 positions
            d1 ← delay of the stops after the pickup
            for each drop-off position j after it, while the car has room on the new ride:
                d2 ← delay of the stops after the drop-off
                growth ← d1·(rate of the stops between) + d2·(rate of the stops after)
                         + own cost of p + change of the λ term + μ·(growth of T_end)
                if growth < best − 1e-9: best ← (car, i, j)
    return best                                                  # ties → lowest car, earliest position
```

* **Why one pass is enough.** A car starts from rest after every stop. An inserted stop therefore moves *all* later stops by the same
  number of seconds. We do not simulate the plan again; we multiply that delay by the number of people it affects.
* **Moving cars.** The first leg starts from the car's real position and speed. A car that can no longer brake for a floor
  overshoots and comes back, and the search knows this.
* **Open doors.** A passenger can join a stop while its doors are opening, open or closing. Closing doors open again.
* **Useless options are skipped.** A new stop is never placed next to a stop at the same floor; joining that stop is always at least as
  good.
* **Safe capacity.** People differ in weight. We plan for the largest number `n` of people (75 kg on average) with
  `75n + 0.32·75·√n ≤ max_weight`, at most `max_persons`. For 1000 kg this is 12, not 13. The load is checked only
  along the new ride.
* **`monotone_ride`** (optional, off) forbids riding away from the destination. That depends on directions, not only on delays,
  so this option uses the older search that simulates every candidate plan.

## Parking

A car without stops moves to the floor where it shortens the **expected response time** to the next call. The demand of a floor is
its number of calls in the last 10 minutes, plus 0.2 for every floor and 1 more for the lobby.

```
R(j, g) = 0.5 · (time until car j is free) + travel time of car j to floor g        (200 s if it does not serve g)

score(f) = Σ_g demand(g) · [ 0.700·R1 + 0.210·R2 + 0.063·R3 + 0.027·R4 ]
           R1 ≤ R2 ≤ R3 ≤ R4: the four fastest cars for floor g, if this car waits at f
```

The four weights say that the nearest car cannot take the call with probability 0.3; then the next one is asked, and so on. The
car moves to the floor with the lowest score, but only if the expected response time drops by more than 0.2 s. There is no delay before
parking, and the free cars (at most 8) are reconsidered after every call, also while they are driving to a parking floor.
In up-peak traffic this keeps cars at the lobby, in inter-floor traffic it spreads them out. All sums are integers, so Python and C++ get exactly
equal results.

## Running behind the class contract: the digital twin

The contract tells the allocator only the calls (`Request`) and, from time to time, the floor and the stop queue of a car
(`ElevatorState`). MCI also needs to know who waits for which car, and the state of the doors. The allocator therefore keeps its
own copy of the building, the **digital twin**:

1. **On a `Request`:** advance the twin to `time_s`, run the search, answer, and add the passenger to the twin.
2. **On an `ElevatorState`:** advance the twin, compare and correct. Motion is deterministic and only boarding times are random, so the
   twin is set to the real time whenever a car leaves a stop or becomes idle. If the reported queue is different, the stops of
   the twin are put in the reported order.

`TwinSync` handles what one report cannot show:

| Situation | Reaction |
|---|---|
| A report without stops names another floor than the twin has | the reported floor is used (version 1 ignored it, see below) |
| A report arrives late or twice | anything older than the last report or the last assignment of that car is ignored |
| Reports are lost | the next report corrects the twin |
| A car stops reporting (several expected reports missing, for more than 20 s) | it gets no calls for 60 s, then one call as a test; each unanswered test doubles the pause |
| The building does not park its cars | the reports show it, and the twin stops predicting parking moves |

**The bug of version 1.** It ignored the floor in reports with an empty queue. After parking moves, the twin had idle cars
1.8–6.5 floors away from their real place on average. Now the error is at most 0.02 floors. Two older claims, that
the contract costs nothing and that parking costs 1–3%, were results of this bug.
[`07_results.md`](07_results.md#73-the-twin-bug-and-two-claims-we-withdraw) has the numbers.

## Complexity

`K` = cars, `n` = stops in a plan, `F` = floors.

| Step | Version 1 | Version 2 |
|---|---|---|
| Search per call | `O(K·n³)`: `O(n²)` candidates, each simulated in `O(n)` | `O(K·n²)`: each candidate in constant time |
| Extra memory of the search | `O(n)` | `O(n)` |
| Parking, one decision for one car | `O(F²·K)` | `O(F²)`, plus `O(F·K)` to find the nearest cars |
| How often parking is decided | once, after a car was idle for 3 s | at once, and for every free car after every call |

If somebody in the car would wait longer than 60 s, the `λ` term needs one loop over the waiting people, so such a candidate costs
`O(n)`. In the runs of the benchmark (5 seeds) and the challenge the longest plan had 8 stops.

**Measured time.** These are three separate measurements; details are in [`07_results.md`](07_results.md#75-computing-time).

* **Python on a PC:** choosing the car became a little shorter (0.09 → 0.08 ms per call in full-day, 0.19 → 0.15 ms in heavy traffic).
  The whole simulated run became **slower**, 0.36 → 1.70 ms per call in full-day traffic, because of the new parking rule. That number contains the
  building, the reports, the answer, and the parking twice (in the building and in the twin).
* **C++ core on a PC (host build):** the answer takes 0–1 µs on average instead of 2–6 µs, plus 0–2 µs of parking after the answer.
* **ESP32-C6 board:** firmware 2.0.0 (version 1) took 1.38 ms per call on average. **Firmware 2.1.0 has not been timed on a board.**
  It sends the answer first and parks afterwards, and `STATS` reports the two times separately.

## What is proven, checked, or only measured

**Proven** (by argument, for the default `monotone_ride = false`):

1. *The short computation equals the full simulation.* Every leg after a stop starts at rest, so an inserted stop adds one constant to all
   later times. The cost is a sum over people, so its change follows from the delays.
2. *There is always an answer if some car serves both floors.* A ride added at the end of a plan shares the car with nobody, so
   capacity cannot forbid it.
3. *Parking cannot go in circles with up to 4 cars.* While demand and plans stay the same, every move lowers one common score by more than
   a fixed amount, and there are finitely many positions. With more cars each car looks at its own 3 nearest others, so this
   argument does not hold. The work is still limited to one decision per car and call.

**Checked by tests:** (1) against a brute-force search on 10,000 random plans: the same positions, cost equal to 1e-9
(`test_insertion_search.py`). The parking choice against a direct formula (`test_parking.py`). Python against C++ in every answer, cost
value and correction (`test_native_parity.py`, on the PC). Without randomness the twin needs zero corrections (`test_twin_sync.py`).

**Only measured, by simulation:** every statement about quality, and the values of all parameters.

**Not claimed:** the method is not "optimal". Each step is the best insertion for the calls known now, under our cost model. Future calls
are unknown and earlier decisions are not changed.

## Parameters

The values were chosen by simulation on other seeds than those in the results. They can be changed in
[`config/settings.json`](../config/settings.json); [`08_parameters_and_formats.md`](08_parameters_and_formats.md) lists all of them. An automatic search
over 8–10 coefficients improved the prototype by less than 0.3%, so we kept simple round values. Ideas that we tried and
rejected are in [`07_results.md`](07_results.md#77-ideas-that-did-not-help).

## Limits of the method

* The gain needs a building that parks its idle cars. If it never does, up-peak journeys are about 2% **longer** than with version 1.
* Cars travel more: up to 21% more than in version 1.
* The careful capacity lowers the throughput of very small cars. In a badly overloaded small building journeys became longer.
* A pickup can only go into the last 24 positions of a plan, and the twin follows at most 128 people at a time. Above that a call still gets a valid
  car, the one that finishes first.

## Baselines (for comparison)

* **Greedy (selfish ETA)**: same insertion search, but minimises only the new passenger's own journey.
* **Nearest car**: minimises only the new passenger's waiting time.
* **Round robin**: cars take turns; best insertion inside the chosen car.

All of these share the same simulator and request lists. See [`07_results.md`](07_results.md).
