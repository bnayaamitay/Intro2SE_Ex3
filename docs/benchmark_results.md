# Benchmark results

Building 'Ariel Tower': 20 floors, 4 cars (e.g. E1: 13 persons, 0.7 floors/s, 0.3 floors/s^2, boarding N(1.0, 0.3) s). Each cell is the mean over 5 seeds of 3600 s of traffic; all algorithms see the same request lists and the same random boarding times. Allocation goes through the class contract (Request -> Response, ElevatorState reports).

Times in seconds. *Journey* = call -> arrival at destination (the objective).

## full_day (~283 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 12.0 | 28.1 | 49.5 | **36.9** | 68.2 | 452 | 0.36 |
| MCI, no parking | 11.8 | 29.1 | 47.7 | 37.3 | 68.8 | 445 | 0.27 |
| Greedy (selfish ETA) | 17.1 | 66.7 | 94.4 | 50.8 | 130.3 | 436 | 0.39 |
| Nearest car | 16.8 | 64.1 | 94.3 | 50.7 | 128.0 | 434 | 0.42 |
| Round robin | 18.6 | 42.9 | 74.7 | 42.0 | 78.9 | 518 | 0.21 |

## up_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 12.0 | 30.2 | 60.6 | **43.8** | 76.1 | 634 | 0.42 |
| MCI, no parking | 13.9 | 30.9 | 52.6 | 47.8 | 81.8 | 594 | 0.42 |
| Greedy (selfish ETA) | 24.0 | 90.7 | 205.9 | 88.9 | 232.0 | 579 | 1.25 |
| Nearest car | 22.1 | 84.7 | 135.1 | 83.1 | 202.8 | 571 | 1.09 |
| Round robin | 24.9 | 61.3 | 94.5 | 56.5 | 106.8 | 756 | 0.30 |

## down_peak (~481 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 15.5 | 39.6 | 68.7 | **42.8** | 79.7 | 690 | 0.37 |
| MCI, no parking | 16.4 | 40.4 | 75.2 | 44.5 | 84.0 | 675 | 0.32 |
| Greedy (selfish ETA) | 28.0 | 83.4 | 144.4 | 64.1 | 141.6 | 633 | 0.47 |
| Nearest car | 28.4 | 86.3 | 123.3 | 65.6 | 145.6 | 626 | 0.44 |
| Round robin | 27.4 | 62.9 | 88.0 | 56.4 | 104.3 | 725 | 0.28 |

## lunch (~363 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 10.8 | 26.5 | 50.5 | 35.7 | 60.5 | 547 | 0.34 |
| MCI, no parking | 9.7 | 25.1 | 47.5 | **34.7** | 62.0 | 555 | 0.27 |
| Greedy (selfish ETA) | 12.9 | 50.4 | 86.7 | 41.5 | 87.5 | 562 | 0.30 |
| Nearest car | 12.3 | 48.0 | 89.6 | 41.1 | 87.8 | 557 | 0.33 |
| Round robin | 19.5 | 48.4 | 71.6 | 44.3 | 83.2 | 619 | 0.21 |

## interfloor (~240 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 11.4 | 25.6 | 46.3 | 31.1 | 53.2 | 446 | 0.37 |
| MCI, no parking | 10.7 | 24.0 | 41.4 | **30.5** | 52.3 | 448 | 0.23 |
| Greedy (selfish ETA) | 15.0 | 50.5 | 85.2 | 39.0 | 87.9 | 443 | 0.30 |
| Nearest car | 15.1 | 50.8 | 81.4 | 39.5 | 88.7 | 443 | 0.31 |
| Round robin | 17.1 | 37.9 | 62.5 | 36.1 | 63.3 | 473 | 0.20 |

## heavy (~713 requests/run)

| Algorithm | Wait avg | Wait p95 | Wait max | Journey avg | Journey p95 | Stops | CPU ms/req |
|---|---:|---:|---:|---:|---:|---:|---:|
| MCI + parking (ours) | 17.2 | 45.2 | 77.7 | 47.2 | 84.3 | 875 | 0.49 |
| MCI, no parking | 17.0 | 44.9 | 77.3 | **46.8** | 83.6 | 873 | 0.47 |
| Greedy (selfish ETA) | 24.2 | 84.8 | 132.9 | 66.8 | 147.9 | 905 | 0.80 |
| Nearest car | 23.9 | 85.3 | 131.7 | 65.8 | 143.2 | 897 | 0.77 |
| Round robin | 41.8 | 86.7 | 120.4 | 77.9 | 139.9 | 926 | 0.50 |
