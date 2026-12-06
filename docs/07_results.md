# 7. Results and conclusions (Task 12)

## Setup

A 20-floor building with 4 cars (13 persons, 2.5 m/s, 1 m/s²; door times 2.0 / 2.5 s; 1 s per
passenger). Six traffic scenarios, each 1 hour long, 5 random seeds each. Every algorithm runs on the
**same request lists** in the same simulator. Full tables: [benchmark_results.md](benchmark_results.md).
To reproduce: `python -m elevator_sim benchmark`.

## Mean journey time (call → arrival), seconds; lower is better

| Scenario | ~calls/h | **MCI + parking (ours)** | MCI, no parking | Round robin | Nearest car | Greedy | Gain vs best baseline |
|---|---:|---:|---:|---:|---:|---:|---:|
| Full day (mixed) | 283 | **33.9** | 38.3 | 43.7 | 78.5 | 96.4 | −22% |
| Up-peak | 481 | **41.8** | 49.0 | 60.2 | 260.7 | 308.0 | −31% |
| Down-peak | 481 | **42.5** | 45.7 | 60.1 | 313.7 | 481.4 | −29% |
| Lunch | 363 | **35.0** | 35.9 | 46.5 | 71.6 | 99.6 | −25% |
| Inter-floor | 240 | **30.1** | 31.6 | 37.7 | 55.6 | 62.6 | −20% |
| Heavy | 713 | **50.7** | 50.9 | 86.2 | 711.5 | 693.1 | −41% |

Mean waiting time with MCI + parking is **9–19 s**, and the 95th percentile is **21–51 s** in every
scenario.

## Conclusions

1. **Counting the delay to others is what matters.** Greedy and nearest-car use the same exact
   insertion search, and they even have better information than round robin. They still collapse under
   load (waits of 10+ minutes). The reason: they ignore the delay a new stop imposes on passengers
   already assigned to the car, so one car keeps absorbing calls while its riders starve. MCI minimises
   the *marginal* cost, the increase of everyone's journey time, and stays stable even at ~710 calls/hour.
2. **Look-ahead and fairness help, at no cost to the average.** Adding the "time until the car is
   free" term (μ = 0.5) and a quadratic penalty for waits above 60 s lowered the mean journey by about
   5% and the worst wait by about 20% compared with plain MCI (tuning data in
   `04_allocation_algorithm.md`). Both terms keep spare capacity for calls the online algorithm cannot
   see yet.
3. **Traffic learning pays off.** Parking idle cars where the demand is (learned from a 10-minute window)
   cuts journey time by 15% in up-peak and 11% over a full day. It gives no benefit in heavy traffic,
   where cars are never idle, so that result is expected.
4. **Destination grouping comes for free.** Merging into an existing stop costs only the boarding time.
   Passengers going to the same or nearby floors therefore share a car automatically, without a separate
   grouping rule.
5. **Predictions are trustworthy.** The ETA shown at the kiosk comes from the same exact model as the
   simulator. With no later calls it is exact to 1e-6 s (a tested property). Under live traffic the
   mean absolute error of the predicted journey is about 2 s (default full-day scenario), because later calls can insert stops before yours.
6. **The embedded implementation is equivalent.** The C++ core that runs on the ESP32 makes **identical
   decisions with identical timings** to the Python reference in every tested scenario. That covers
   4 algorithms × 5 traffic presets plus TCP end-to-end, so every simulation result above also holds
   for the microcontroller. On the PC host build a decision takes a few microseconds.

## Limitations and next steps

* **Allowing wrong-direction rides.** `monotone_ride` is off by default because it gives about 2% better
  journey times. Buildings that prefer never moving a passenger away from their destination can turn it
  on. Note that the baselines degrade much more than MCI without this constraint.
* **Hardware validation.** The firmware core is verified through the host build and a TCP bridge. The
  real-board steps (flashing, latency over WiFi) are documented in `05_testing_strategy.md` §"On the
  real ESP32" and still need to be performed with the physical board.
* **Possible extensions:**
  * re-sequencing an existing plan (not only inserting into it);
  * sampling likely future calls from the learned traffic model (rollout);
  * an energy term in the objective;
  * multiple buildings or zones.
