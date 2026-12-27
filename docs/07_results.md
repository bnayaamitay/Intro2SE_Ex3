# 7. Results and conclusions (Task 12)

**In short:** our method (MCI with parking) has the shortest mean journey in all six traffic scenarios, 21–35% below the
best simple method. Version 2 of the algorithm shortened the mean journey by 1–18% against version 1. The price is up to
21% more car travel, and most of this improvement needs a building that parks its idle cars.

## Setup

The building in [`config/building.json`](../config/building.json): 20 floors, 4 cars E1–E4
(13 persons / 1000 kg, 0.7 floors/s, 0.3 floors/s², doors 2.0 / 2.5 s, boarding time per person
N(1.0 s, 0.3 s) with a minimum of 0.4 s). Six traffic scenarios, each 1 hour long.
Every algorithm runs on the **same request lists with the same random boarding times**, and every
decision goes through the contract (`Request` → `Response`, `ElevatorState` reports). All results on this page are
simulations on a PC, except where a real board is named.

## 7.1 Against simple methods

Mean journey time (call → arrival) in seconds, 5 seeds, lower is better. Full tables:
[benchmark_results.md](benchmark_results.md). To reproduce: `python -m elevator_sim benchmark`.

| Scenario | ~calls/h | **MCI + parking (ours)** | MCI, no parking | Round robin | Nearest car | Greedy | Ours vs best simple method |
|---|---:|---:|---:|---:|---:|---:|---:|
| Full day (mixed) | 283 | **30.8** | 36.8 | 42.1 | 50.3 | 50.3 | −27% |
| Up-peak | 481 | **36.7** | 48.2 | 56.4 | 77.3 | 82.9 | −35% |
| Down-peak | 481 | **39.4** | 43.9 | 56.5 | 66.2 | 66.1 | −30% |
| Lunch | 363 | **32.5** | 34.4 | 44.3 | 41.0 | 41.0 | −21% |
| Inter-floor | 240 | **28.3** | 30.2 | 36.1 | 38.9 | 38.9 | −22% |
| Heavy | 713 | **46.5** | 46.8 | 77.6 | 64.0 | 66.1 | −27% |

Our mean wait is 8–16 s and the 95th percentile is 20–43 s, against 39–89 s for the simple methods.

In this table the simple methods do not park their cars. For a stricter comparison we gave them **our parking** and ran 100
seeds (6000–6099). Our choice of car alone is then worth 10–28% (mean of the paired changes ± 95% confidence interval):

| Scenario | Ours | Round robin | Nearest car | Greedy | Ours vs best of them |
|---|---:|---:|---:|---:|---:|
| Full day | **31.6** | 41.8 | 35.2 | 35.2 | −10.2 ± 0.4% |
| Up-peak | **36.6** | 55.6 | 41.6 | 41.7 | −11.9 ± 0.5% |
| Down-peak | **39.9** | 54.8 | 47.5 | 47.6 | −16.0 ± 0.5% |
| Lunch | **32.7** | 44.6 | 37.1 | 37.2 | −11.9 ± 0.4% |
| Inter-floor | **28.1** | 34.8 | 32.0 | 32.0 | −12.1 ± 0.5% |
| Heavy | **46.5** | 77.8 | 64.6 | 65.8 | −28.0 ± 0.6% |

## 7.2 Version 1 against version 2

Version 1 is commit `8fe92b9` (firmware 2.0.0), version 2 is the current code (firmware 2.1.0). What changed is explained in
[`04_allocation_algorithm.md`](04_allocation_algorithm.md). We ran both on 100 seeds (6000–6099) that were not used to tune
anything. *Change* is the mean of the 100 paired changes, with a 95% confidence interval. "p95 wait" is the 95th percentile,
"longest wait" the mean over the runs of the longest wait in a run. Times in seconds.

| Building, traffic | Journey v1 → v2 | Change | p95 wait | Longest wait | Car travel |
|---|---|---:|---|---|---:|
| Default, full day | 37.2 → 31.6 | −15.1 ± 0.5% | 28.2 → 21.4 | 50.3 → 40.9 | +12% |
| Default, up-peak | 44.5 → 36.6 | −17.7 ± 0.5% | 30.7 → 25.0 | 61.4 → 46.2 | +21% |
| Default, down-peak | 42.7 → 39.9 | −6.7 ± 0.3% | 38.7 → 33.3 | 68.9 → 60.7 | +4% |
| Default, lunch | 36.2 → 32.7 | −9.6 ± 0.4% | 27.2 → 23.1 | 48.6 → 43.6 | +9% |
| Default, inter-floor | 31.5 → 28.1 | −10.8 ± 0.4% | 26.8 → 19.7 | 47.4 → 37.7 | +8% |
| Default, heavy | 47.5 → 46.5 | −2.2 ± 0.4% | 45.6 → 42.9 | 77.3 → 73.1 | +1% |
| Challenge, full day | 32.5 → 29.0 | −11.0 ± 0.5% | 27.7 → 23.9 | 49.6 → 46.6 | +10% |
| Challenge, up-peak | 36.9 → 31.8 | −13.9 ± 0.4% | 30.0 → 26.6 | 57.5 → 52.8 | +13% |
| Challenge, down-peak | 37.5 → 35.3 | −5.9 ± 0.3% | 37.6 → 32.9 | 66.4 → 61.7 | +2% |
| Challenge, lunch | 32.3 → 29.5 | −8.6 ± 0.4% | 28.0 → 25.2 | 52.2 → 49.2 | +8% |
| Challenge, inter-floor | 33.1 → 31.1 | −5.9 ± 0.4% | 32.5 → 31.0 | 60.9 → 58.6 | +7% |
| Challenge, heavy | 44.8 → 43.9 | −2.0 ± 0.4% | 52.1 → 49.7 | 81.0 → 78.4 | +1% |
| Challenge, the 48 given calls | 31.7 → 25.9 | −18.2 ± 0.6% | 23.2 → 16.2 | 30.4 → 27.7 | +11% |
| Hotel, full day | 33.1 → 27.7 | −16.4 ± 0.4% | 25.4 → 20.1 | 48.8 → 43.2 | +11% |
| Hotel, lunch | 32.1 → 27.9 | −13.0 ± 0.3% | 24.6 → 19.9 | 47.6 → 43.2 | +8% |
| Hotel, heavy | 38.2 → 36.5 | −4.5 ± 0.3% | 39.1 → 37.6 | 75.9 → 73.5 | +4% |
| Clinic, full day | 32.5 → 30.3 | −6.7 ± 0.5% | 27.4 → 26.1 | 47.1 → 45.0 | +4% |
| Clinic, lunch | 32.8 → 31.3 | −4.7 ± 0.6% | 28.7 → 28.1 | 51.8 → 49.2 | +4% |
| Clinic, heavy | 47.5 → 47.0 | −1.0 ± 0.7% | 57.0 → 56.4 | 88.0 → 81.9 | +2% |

*Challenge* is the other team's building in `challenge/`. *Hotel* has floors −3..36 and 6 cars in zones. *Clinic* has floors
−1..7 and 2 small, slow cars, with 0.4 times the calls. Everybody was delivered in all 1,900 runs of each version.

The journey, wait and travel values of every run are in [version_comparison.csv](version_comparison.csv). One row can be
checked with the normal program, in this version and in a checkout of `8fe92b9`; for example up-peak with seed 6000 gives a
mean journey of 44.75 s in version 1 and 36.30 s in version 2:

```bash
python -m elevator_sim simulate --preset up_peak --seed 6000
```

## 7.3 The twin bug, and two claims we withdraw

Version 1 had a bug: when a car reported an empty stop queue, the allocator **ignored the floor in that report**. After a
parking move its digital twin could believe an idle car was somewhere else. Measured at every call, on the default building:

| Mean error of the twin for idle cars (floors) | Full day | Up-peak | Down-peak | Lunch | Inter-floor | Heavy |
|---|---:|---:|---:|---:|---:|---:|
| Version 1 | 4.72 | 6.51 | 3.56 | 3.07 | 3.35 | 1.78 |
| Version 2 | 0.02 | 0.00 | 0.01 | 0.02 | 0.02 | 0.01 |

If we give the version 1 rule the true state of the building, its journeys become 1–10% shorter, so in several scenarios this bug
was a large part of the problem. In version 2 the true state changes the mean journey by at most 0.1%. The bug also produced two wrong
statements in earlier versions of this page:

* *"The contract did not cost optimality."* It did cost us, because we did not use all the information in the reports. In
  full-day traffic version 1 was even 7.8% **better** when it received no reports at all.
* *"Parking costs 1–3% in lunch, inter-floor and heavy traffic."* That was the bug, not parking. With a correct twin and the
  new parking rule, parking helps in all 19 rows above.

## 7.4 What the gains depend on

**The building must park its idle cars.** Mean journey of version 2, without and with parking:

| | Full day | Up-peak | Down-peak | Lunch | Inter-floor | Heavy |
|---|---:|---:|---:|---:|---:|---:|
| No parking | 37.4 | 48.5 | 43.8 | 34.5 | 29.8 | 46.8 |
| Parking | 31.6 | 36.6 | 39.9 | 32.7 | 28.1 | 46.5 |
| Change | −15.7 ± 0.4% | −24.5 ± 0.4% | −9.1 ± 0.3% | −5.3 ± 0.5% | −5.6 ± 0.4% | −0.8 ± 0.3% |

If the settings promise parking but the building never does it, version 2 notices this from the reports. It then
changes the journey against version 1 by −1.4% to −4.5% in five scenarios, but **up-peak is 1.8 ± 0.3% worse**. With parking switched off
on both sides the two versions are nearly equal (−1.3% to +0.1% on the default building).

**Reports can be lost.** Journey of version 2 against version 1 under the same fault, 40 seeds (6000–6039):

| Fault | Default, full day | Default, up-peak | Default, heavy | Challenge, full day |
|---|---:|---:|---:|---:|
| 30% of the reports lost | −13.8 ± 0.8% | −16.3 ± 0.8% | −2.7 ± 0.5% | −10.3 ± 0.7% |
| 60% lost | −12.1 ± 0.8% | −14.1 ± 0.9% | −1.9 ± 0.7% | −8.5 ± 0.7% |
| No reports at all | −6.6 ± 0.9% | −12.2 ± 1.1% | −0.9 ± 0.6% | −7.2 ± 0.9% |
| 30% late by 0.5–5 s | −16.2 ± 0.6% | −18.5 ± 0.7% | −4.1 ± 0.6% | −11.5 ± 0.7% |
| 30% sent twice | −15.5 ± 0.7% | −18.3 ± 0.6% | −2.4 ± 0.5% | −11.3 ± 0.7% |
| Allocator restarts after 20 minutes | −15.4 ± 0.7% | −17.7 ± 0.7% | −2.4 ± 0.6% | −10.8 ± 0.8% |
| Car E2 stands still and silent for 15 minutes | −33.0 ± 2.8% | −54.4 ± 2.8% | −39.4 ± 1.6% | −29.3 ± 2.7% |

In the last row the longest wait stays very long in both versions (means of 876–985 s in version 1, 848–928 s in version 2): people who were already sent to that car cannot be
moved, because an answer is final.

## 7.5 Computing time

These are three different measurements. They must not be compared with each other.

**1. The whole simulation in Python (PC).** The column "CPU ms/req" in [benchmark_results.md](benchmark_results.md) is *not* the time
of a decision. It is the time of the complete simulated run divided by the number of calls: the building, the reports, the
answers and the parking. For *MCI + parking* it **rose**: 0.36 → 1.70 ms in full-day, 0.42 → 1.13 ms in up-peak and 0.49 → 0.61 ms in
heavy traffic. Separate timers show where it goes (same seeds, one process, so the totals are lower than in the table):

| ms per call | Full day v1 → v2 | Up-peak v1 → v2 | Heavy v1 → v2 |
|---|---|---|---|
| Answer (choose the car) | 0.09 → 0.08 | 0.14 → 0.11 | 0.19 → 0.15 |
| Parking in the allocator's twin | in the other rows → 0.45 | in the other rows → 0.26 | in the other rows → 0.06 |
| Parking in the simulated building | in the other rows → 0.38 | in the other rows → 0.21 | in the other rows → 0.05 |
| State reports | 0.04 → 0.04 | 0.03 → 0.04 | 0.02 → 0.03 |
| Rest of the simulation | 0.09 → 0.07 | 0.09 → 0.07 | 0.09 → 0.07 |
| **Whole run** | 0.23 → 1.01 | 0.27 → 0.69 | 0.29 → 0.37 |

So the new parking rule is what costs time. It compares every floor with every other floor, and it does so for every free car after
every call (version 1 decided once, after a car was idle for 3 s). In a simulation this happens twice: in the building and in the twin.
The more cars are idle, the more work it is.

**2. The C++ core on the PC (host build).** `STATS` after one hour of each scenario (seed 0) and after the challenge list:

| µs per call | Version 1 (2.0.0) | Version 2 (2.1.0) |
|---|---:|---:|
| Answer, average | 2–6 | 0–1 |
| Answer, longest | 5–18 | 3–6 |
| Parking after the answer, average | not reported separately | 0–2 |
| Parking after the answer, longest | not reported separately | 6–18 |

`STATS` rounds averages down to whole microseconds. The answer became shorter here because the search does less work; the parking is
extra work that comes after the answer.

**3. On the ESP32 board.** Only version 1 was measured: **firmware 2.0.0 needed 1376 µs (1.38 ms) per call on average** on a real
ESP32-C6. **Firmware 2.1.0 has not been timed on a board**, so we do not say that it is faster there.

## 7.6 Four-elevator challenge (another team's building)

The building and morning request list in [`challenge/`](../challenge/) (`four-elevators.config.json`, `requests.morning.csv`,
48 requests). One run per algorithm; every algorithm delivered all 48 requests. Here all methods park their cars, except in the row that says
otherwise. To reproduce: `python -m elevator_sim -b challenge/four-elevators.config.json
simulate -r challenge/requests.morning.csv -a <mci|greedy|nearest|round_robin> [--no-parking]`.

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Total journey (s) | Stops | Distance (floors) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | **5.2** | **17.2** | 29.9 | **26.2** | **50.4** | **1259** | 86 | 719 |
| MCI, no parking | 9.9 | 21.5 | **24.3** | 32.6 | 51.4 | 1563 | 76 | **502** |
| Round robin | 11.9 | 40.3 | 60.5 | 33.2 | 63.5 | 1593 | 89 | 765 |
| Nearest car | 6.8 | 35.8 | 52.1 | 30.7 | 56.8 | 1473 | 83 | 685 |
| Greedy | 7.2 | 34.4 | 41.2 | 29.6 | 56.8 | 1420 | 84 | 708 |

* MCI + parking has the shortest total journey: 11% below greedy, 14% below nearest car, 21% below round robin.
* Parking shortens the total by 19% (1563 → 1259 s), with 43% more travel, and the longest wait is 5.6 s longer.
* Version 1 needed 1575 s on the same list, so version 2 is 20% shorter. This is a single run; the row "the 48 given
  calls" in 7.2 repeats it with 100 different sets of boarding times.
* **Host build:** `metrics_esp32.json` and `output_esp32.csv` (`mci@host-firmware`, firmware core 2.1.0) come from the C++
  core running on the PC. The output file is identical to Python's `output_mci.csv`. The round trip of 0.02 ms is a pipe to a local
  process, **not** WiFi.
* **Real board, firmware 2.0.0 (version 1 of the algorithm):** `metrics_esp32_board.json` and `output_esp32_board.csv`
  (`mci@esp32`) are a run on a real ESP32-C6 over WiFi. All 48 requests were delivered in 1575 s in total, and the output file was identical to
  the Python output of version 1. The round trip was 58.13 ms on average and 246.65 ms at most, the computation on the board
  1376 µs per call on average. These files were kept as measured. They differ from the current `output_mci.csv` (28 of 48 calls get
  another car) because the algorithm changed.

## 7.7 Ideas that did not help

Tried on a prototype of version 2 while it was designed. They are not in the code and were not measured again on the final version.
Negative is better.

| Idea | Effect on the mean journey | Decision |
|---|---|---|
| Re-ordering existing plans, not only inserting | −0.04% | no: much code for almost nothing |
| Trying 8 / 32 / 64 random futures for each decision | +0.4 / −1.2 / −0.8% (few seeds) | no: about 800 times the computation at 32 |
| Searching 8–10 coefficients of the cost automatically | −0.13 / −0.27% | no: risk of fitting the test traffic |
| Extra term for where the idle cars remain | −0.05% | no: doubles the work |
| Quadratic value for waiting work | +0.80% | worse |
| Holding a car 3 / 6 s for more passengers | +2.05 / +4.6% | worse |
| Other fairness rules, other demand windows, other lobby weights | about 0 | the simple ones stay |

## 7.8 Conclusions

1. **Count the delay to others.** Greedy and nearest car use the same exact search, but ignore the people already assigned to
   the car. In the benchmark our journeys are 21–56% shorter than theirs, and with the same parking for everybody still 10–30%.
2. **Good information is worth as much as a good rule.** Correcting the twin alone made the old rule 1–10% better.
3. **Idle cars are a resource.** Parking for the next call is the largest single gain in quiet and up-peak traffic. It is paid
   for with car travel.
4. **Destination grouping comes for free.** Joining an existing stop costs only the boarding time, so people going to the same
   floor share a car without a separate rule.
5. **The predicted times are honest.** The kiosk uses the same motion model as the simulator. Without randomness and later calls the
   prediction is exact; later calls can only add stops before yours.
6. **The C++ core equals Python.** The tests compare every answer, every cost value and every twin correction in four
   buildings, all traffic presets and all report faults. This is shown on the host build. On a real board it was
   confirmed for version 1 only.

## 7.9 Limits

* **Not "optimal".** Each decision is the best insertion under our cost model for the calls known at that moment. The future is
  unknown, answers are final and plans are never re-ordered. We have no proof of how far the result is from the best possible one.
* **More car travel:** up to 21% more than version 1 and up to 57% more than without parking (both in up-peak). Energy
  is not part of the objective.
* **Uneven results are only partly better.** The spread of the mean journey between seeds is lower in 8 of the 19 rows of 7.2 and
  *higher* in 11 (for example up-peak: standard deviation 1.20 → 1.27 s). The longest wait seen in any of the 100 runs rose in two rows:
  challenge inter-floor 81 → 85 s, clinic full day 70 → 81 s.
* **Small gains under heavy load** (1–4.5%): no car is idle, so parking cannot help.
* **An overloaded small building can get worse.** With 1.6 times the heavy traffic in the clinic, version 1 stopped with an error
  ("no elevator can serve") in 25 of 40 runs. Version 2 always finishes, but in the 15 runs that version 1 survived its mean journey is
  longer: 88 → 134 s. The reason is the careful capacity: version 2 plans 3 and 5 people for the two small cars instead of 4 and 6. With the
  full capacity it needed 82 s in the same 15 runs, but then people were left behind because of the weight limit.
* **One measured board run**, with firmware 2.0.0 and the challenge list. Long runs, other buildings and firmware 2.1.0 have not been
  measured on hardware.
* **Next steps:** measure 2.1.0 on the board, choose the planned capacity by load, add travel or energy to the objective, and test
  with the buildings of other teams.
