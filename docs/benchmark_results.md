# Benchmark results

Building: 20 floors, 4 cars x 13 persons, 2.5 m/s, 1.0 m/s^2. Each cell is the mean over 5 seeds of 3600 s of traffic; all algorithms see the same request lists.

Times in seconds. *Journey* = call -> arrival at destination (the objective).

## full_day (~283 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 9.1 | 23.3 | 39.8 | **33.9** | 60.9 | 459 | 0.19 |
| MCI, no parking | 11.9 | 28.3 | 49.9 | 38.3 | 72.3 | 441 | 0.13 |
| Greedy (selfish ETA) | 24.5 | 100.6 | 711.6 | 96.4 | 373.7 | 461 | 0.44 |
| Nearest car | 14.2 | 48.9 | 372.5 | 78.5 | 243.5 | 432 | 0.22 |
| Round robin | 19.1 | 45.5 | 75.3 | 43.7 | 81.8 | 513 | 0.07 |

## up_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 10.7 | 28.7 | 58.0 | **41.8** | 72.6 | 644 | 0.21 |
| MCI, no parking | 14.5 | 32.3 | 55.6 | 49.0 | 83.8 | 595 | 0.20 |
| Greedy (selfish ETA) | 78.0 | 494.2 | 1571.3 | 308.0 | 1346.3 | 705 | 6.45 |
| Nearest car | 73.9 | 421.6 | 1407.1 | 260.7 | 1151.5 | 621 | 3.27 |
| Round robin | 26.9 | 65.5 | 99.7 | 60.2 | 116.3 | 738 | 0.10 |

## down_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 14.6 | 36.7 | 62.2 | **42.5** | 76.8 | 690 | 0.18 |
| MCI, no parking | 16.9 | 41.1 | 66.0 | 45.7 | 84.6 | 667 | 0.17 |
| Greedy (selfish ETA) | 242.1 | 1700.0 | 4268.9 | 481.4 | 2637.0 | 757 | 11.21 |
| Nearest car | 108.0 | 631.7 | 2340.5 | 313.7 | 1540.9 | 669 | 1.91 |
| Round robin | 29.1 | 67.5 | 92.7 | 60.1 | 110.7 | 716 | 0.09 |

## lunch (~363 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 9.5 | 24.8 | 49.2 | **35.0** | 61.0 | 542 | 0.18 |
| MCI, no parking | 10.1 | 26.9 | 44.7 | 35.9 | 63.0 | 542 | 0.13 |
| Greedy (selfish ETA) | 24.6 | 103.5 | 1034.9 | 99.6 | 425.2 | 579 | 0.56 |
| Nearest car | 12.5 | 41.3 | 272.7 | 71.6 | 237.2 | 549 | 0.22 |
| Round robin | 20.7 | 51.2 | 74.7 | 46.5 | 87.5 | 611 | 0.08 |

## interfloor (~240 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 9.6 | 21.4 | 43.6 | **30.1** | 49.8 | 444 | 0.23 |
| MCI, no parking | 10.9 | 24.9 | 43.6 | 31.6 | 54.8 | 442 | 0.13 |
| Greedy (selfish ETA) | 21.9 | 83.6 | 483.8 | 62.6 | 206.1 | 450 | 0.26 |
| Nearest car | 17.7 | 73.0 | 274.4 | 55.6 | 175.1 | 442 | 0.15 |
| Round robin | 17.7 | 40.4 | 69.2 | 37.7 | 66.6 | 473 | 0.07 |

## heavy (~713 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 19.3 | 50.7 | 77.4 | **50.7** | 89.3 | 849 | 0.27 |
| MCI, no parking | 19.4 | 52.5 | 76.9 | 50.9 | 91.2 | 848 | 0.27 |
| Greedy (selfish ETA) | 608.0 | 3206.4 | 4873.2 | 693.1 | 3397.1 | 998 | 274.08 |
| Nearest car | 584.3 | 3091.7 | 4776.7 | 711.5 | 3587.2 | 984 | 242.43 |
| Round robin | 45.9 | 93.7 | 123.0 | 86.2 | 157.2 | 899 | 0.21 |
