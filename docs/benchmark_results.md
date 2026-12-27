# Benchmark results

Building 'Ariel Tower': 20 floors, 4 cars (e.g. E1: 13 persons, 0.7 floors/s, 0.3 floors/s^2, boarding N(1.0, 0.3) s). Each cell is the mean over 5 seeds of 3600 s of traffic; all algorithms see the same request lists and the same random boarding times. Allocation goes through the class contract (Request -> Response, ElevatorState reports).

Times in seconds. *Journey* = call -> arrival at destination (the objective).

## full_day (~283 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 7.9 | 20.7 | 42.0 | **30.8** | 53.4 | 487 | 1.70 |
| MCI, no parking | 11.8 | 28.6 | 45.5 | 36.8 | 67.8 | 449 | 0.26 |
| Greedy (selfish ETA) | 17.9 | 69.8 | 105.2 | 50.3 | 123.6 | 433 | 0.31 |
| Nearest car | 18.0 | 68.3 | 104.3 | 50.3 | 124.1 | 431 | 0.32 |
| Round robin | 18.8 | 43.9 | 75.4 | 42.1 | 78.9 | 519 | 0.24 |

## up_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 8.4 | 25.1 | 54.2 | **36.7** | 66.6 | 701 | 1.13 |
| MCI, no parking | 14.1 | 31.1 | 58.4 | 48.2 | 83.0 | 595 | 0.34 |
| Greedy (selfish ETA) | 22.3 | 87.0 | 136.9 | 82.9 | 204.5 | 578 | 0.47 |
| Nearest car | 21.8 | 84.4 | 121.0 | 77.3 | 175.9 | 565 | 0.43 |
| Round robin | 24.8 | 61.2 | 97.0 | 56.4 | 106.9 | 756 | 0.33 |

## down_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 12.9 | 32.8 | 62.6 | **39.4** | 72.7 | 705 | 1.10 |
| MCI, no parking | 16.1 | 38.8 | 62.7 | 43.9 | 82.0 | 674 | 0.34 |
| Greedy (selfish ETA) | 29.1 | 86.2 | 122.8 | 66.1 | 147.1 | 629 | 0.38 |
| Nearest car | 28.8 | 85.2 | 124.8 | 66.2 | 148.5 | 627 | 0.38 |
| Round robin | 27.4 | 62.9 | 88.0 | 56.5 | 104.5 | 725 | 0.31 |

## lunch (~363 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 8.6 | 23.1 | 38.7 | **32.5** | 57.8 | 582 | 1.47 |
| MCI, no parking | 9.8 | 25.9 | 40.1 | 34.4 | 60.4 | 560 | 0.28 |
| Greedy (selfish ETA) | 12.7 | 48.8 | 86.7 | 41.0 | 86.6 | 566 | 0.31 |
| Nearest car | 12.3 | 46.7 | 87.1 | 41.0 | 86.9 | 558 | 0.30 |
| Round robin | 19.6 | 48.4 | 71.6 | 44.3 | 83.2 | 620 | 0.28 |

## interfloor (~240 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 9.2 | 20.4 | 38.5 | **28.3** | 45.8 | 452 | 1.91 |
| MCI, no parking | 10.7 | 25.0 | 40.9 | 30.2 | 51.2 | 450 | 0.28 |
| Greedy (selfish ETA) | 15.6 | 55.5 | 93.5 | 38.9 | 86.8 | 445 | 0.29 |
| Nearest car | 15.7 | 55.5 | 89.4 | 38.9 | 86.6 | 445 | 0.30 |
| Round robin | 17.2 | 38.9 | 63.7 | 36.1 | 62.9 | 473 | 0.25 |

## heavy (~713 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 16.3 | 43.0 | 70.2 | **46.5** | 82.2 | 884 | 0.61 |
| MCI, no parking | 16.2 | 43.9 | 71.2 | 46.8 | 82.9 | 875 | 0.42 |
| Greedy (selfish ETA) | 24.8 | 88.9 | 131.4 | 66.1 | 147.1 | 912 | 0.51 |
| Nearest car | 22.6 | 84.0 | 128.7 | 64.0 | 139.1 | 901 | 0.48 |
| Round robin | 41.5 | 87.5 | 120.3 | 77.6 | 142.4 | 925 | 0.43 |
