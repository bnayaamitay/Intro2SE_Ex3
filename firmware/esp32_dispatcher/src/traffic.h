// Recent calls and idle-car parking (C++ mirror of src/elevator_sim/dispatch/traffic.py).
#pragma once
#include <stdint.h>

#include "planner.h"

namespace sed {

constexpr int MAX_CALLS = 512;       // calls remembered inside the demand window (Python: MAX_CALLS)

// Python: TrafficAnalyzer. Sliding window of calls: their rate, and how many started on each floor.
class TrafficAnalyzer {
 public:
  void reset(double window_s, int floor_min);
  void record(double time, int src);
  double callsPerMin(double now);
  int callsFrom(int floor) const;    // inside the window at the last `expire`
  void expire(double now);

 private:
  double window_ = 600.0, first_ = 0.0;
  bool any_ = false;
  int floorMin_ = 0;
  double time_[MAX_CALLS];
  uint8_t src_[MAX_CALLS];           // floor - floorMin_
  uint16_t from_[MAX_FLOORS];
  int head_ = 0, count_ = 0;
};

// Where a car will have nothing left to do, and how soon (Python: Simulation.next_free).
struct Free {
  int floor;
  double seconds;
};

// Python: ParkingPolicy. Integer arithmetic only, so that equal floors tie exactly.
class ParkingPolicy {
 public:
  static constexpr int NEAREST_OTHERS = 3;
  static constexpr int32_t UNSERVED_MS = 200000;

  void configure(const Params* params, int ncars, const int* floors, int nfloors, int lobby, double lobby_prior,
                 double uniform_prior, double unavailable_prob, double busy_weight, double min_gain_s);
  // Floor to move `car` to; false: stay at (or on the way to) the place where it is free.
  bool choose(int car, const Free* free, TrafficAnalyzer& calls, double now, int* out);

 private:
  int32_t travel(int car, int from, int to) const;
  int64_t score(int car, int floor, int64_t limit) const;

  const Params* params_ = nullptr;
  const int* floors_ = nullptr;
  int ncars_ = 0, nfloors_ = 0, lobby_ = 0, nshares_ = 1;
  double lobbyPrior_ = 1.0, uniformPrior_ = 0.2, busyWeight_ = 0.5;
  int32_t minGainMs_ = 0;
  int32_t shares_[NEAREST_OTHERS + 1];
  int32_t weights_[MAX_FLOORS];                  // expected calls per floor, in tenths
  int32_t near_[MAX_FLOORS][NEAREST_OTHERS];     // response times of the nearest other cars, ascending
};

}  // namespace sed
