# 4. The allocation method: Marginal-Cost Insertion (MCI) (Task 5)

## Idea

Each car owns an ordered **stop plan**. When a destination call `(s, d)` arrives, we try *every*
feasible way of inserting "pick up at `s`" and "drop off at `d`" into *every* car's plan. For each
candidate we **simulate the whole plan forward** with the exact motion and door model, and we compute
how much the total cost of that car's passengers would grow. The candidate with the smallest growth
wins, and the passenger is told the car's id (E1, E2, …) immediately.

Because the cost includes the **delay imposed on passengers already assigned**, MCI avoids the classic
failure of "nearest car" and greedy methods. Those methods keep adding stops to one car and starve the
people already riding it: in our benchmark greedy's worst wait reached about 206 s (up-peak, mean of 5 seeds), while MCI's worst stayed below about 78 s.

## Pseudocode

```
assign(call p = (τ, s, d), building state from the digital twin):
    best ← none
    for car in cars:                                   # K cars
        base ← evaluate(car, car.plan).cost
        for each pickup option (merge into a stop at floor s, or a new stop at position i):
            for each drop-off option after the pickup (merge at floor d, or a new stop at j):
                cand ← plan with both insertions
                ev ← evaluate(car, cand)               # forward simulation
                if ev.feasible and ev.cost − base < best.score − ε:
                    best ← (car, positions, ev)
    return best                                        # ties → lowest car id, earliest position

evaluate(car, plan):
    start from the car's real state: position x, velocity v, door phase and time left
      - DOOR_OPENING: the current stop finishes opening at phase_end
      - DWELL:        new boarders board now; the dwell is extended by t_b each
      - DOOR_CLOSING: if someone joins this stop, doors re-open (proportionally to how far they had closed)
    for each stop:
        reject if moving would carry a rider the wrong way      (only if monotone_ride)
        t += travel_time(x, v → stop)                           # trapezoidal profile, may brake and return
        T = t + t_open
        alight dropoffs at T, board pickups at T; reject if load > Q
        t = T + max(t_dwell, n_a·t_a + n_b·t_b) + t_close
    cost = Σ_p [ w_w·W_p + w_r·R_p + λ·max(0, W_p − W_max)² ] + μ·(t_end − now)
```

Candidate generation skips dominated options. A new stop is never placed right next to a stop on the
same floor, because merging into that stop is always at least as good. In door phases the stop being
served cannot be preceded by a new stop.

## Complexity

With `n` stops in a plan there are `O(n²)` candidates per car, each evaluated in `O(n + riders)`, so
`O(K·n³)` per call. In practice `n` ≤ ~15: Python needs about 0.1–5 ms per call. On the PC host build
the C++ core takes a few microseconds; on the ESP32 we expect it to stay far below human-noticeable latency (an estimate: no board was measured).

## Built-in features

| Feature | How |
|---|---|
| Destination grouping | merging into an existing stop costs only the boarding time, so people with the same or adjacent destinations end up in the same car naturally |
| Exact ETA shown to the passenger | `predicted_wait` and `predicted_journey` come from the same forward simulation; they are exact when no later call changes the plan |
| Fairness | quadratic penalty on waits beyond `W_max` (default 60 s, `λ = 0.05`) |
| Look-ahead (spare capacity) | `μ·T_end` (default `μ = 0.5`) keeps cars free for calls not yet seen |
| Physical realism | a moving car that can no longer brake for a floor must overshoot and come back; the planner knows this |
| Capacity | hard constraint, checked at every stop |
| Optional no-wrong-way rides | `monotone_ride = true` |
| Traffic learning + parking | `TrafficAnalyzer` keeps a sliding 10-min window of calls. After 3 s idle, a car parks at the floor that minimises the demand-weighted distance to the nearest car (greedy k-median). In up-peak this sends idle cars to the lobby; in inter-floor traffic it spreads them out |

## Running behind the class contract: the digital twin

The contract tells the allocator only the call (`Request`) and, from time to time, where each car is
and which floors it will stop at (`ElevatorState`). MCI needs more: who is waiting for which car, the
stop order, and the door phase of every car. `TwinAllocator` (`dispatch/allocator.py`, and `twin.cpp`
on the ESP32) therefore keeps its own **deterministic copy of the building**:

1. **On a Request:** advance the twin to `time_s`, run the insertion search above on every car, answer
   with the best car, and insert the passenger into that car exactly as the building's car controller
   will (cheapest position, `MODE_MARGINAL`).
2. **On an ElevatorState:** advance the twin and reconcile. Motion is deterministic and only boarding
   times are random, so the twin is re-timed at the moments that end a dwell: when a report shows the
   car *departing* a stop or becoming *idle*. If the reported `queue` differs (a building that orders
   stops differently), the twin's stops are re-ordered to it, and people whose stop disappeared are
   treated as already picked up or delivered.

The twin plans with the mean boarding time (the real one is unknown in advance). With `std = 0` it is
exact (zero corrections, tested for all four algorithms). Every request draws its random number from
the contract seed in request order, so all algorithms face the same people.

## Parameter tuning

The weights below were tuned on the earlier metre-based model of the same building (2.5 m/s, 1 m/s²);
the contract building uses equivalent values in floors (0.7 floors/s, 0.3 floors/s²), so the defaults
were kept.

Mean journey time averaged over 6 traffic presets × 8 seeds (1 hour each); "max wait" is the mean of
the worst wait per run. *nm* = `monotone_ride` off.

| Variant | Mean journey [s] | Max wait [s] |
|---|---:|---:|
| plain MCI (μ = 0, λ = 0.02 / 90 s, monotone on), 5 seeds | 41.1 | — |
| μ = 0.3 | 39.9 | — |
| μ = 0.5 | 39.7 | — |
| μ = 0.8 | 40.1 | — |
| μ = 1.2 | 40.4 | — |
| μ = 0.5, nm, λ = 0.02 / 90 s | 39.0 | 58.4 |
| μ = 0.5, nm, λ = 0 | 39.0 | 59.3 |
| **μ = 0.5, nm, λ = 0.05 / 60 s (default)** | **38.95** | **54.0** |

Turning parking off raised the mean waiting time in every preset except *heavy*: for example from
10.7 s to 13.1 s over the full day and from 14.8 s to 16.9 s in up-peak.

## Baselines (for comparison)

* **Greedy (selfish ETA)**: same insertion search, but minimises only the new passenger's own journey.
* **Nearest car**: minimises only the new passenger's waiting time.
* **Round robin**: cars take turns; best insertion inside the chosen car.

All of these share the same simulator and request lists. See [`07_results.md`](07_results.md).
