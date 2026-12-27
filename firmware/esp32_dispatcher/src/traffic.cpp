// See traffic.h. Keep the arithmetic order identical to the Python reference.
#include "traffic.h"

#include <math.h>

namespace sed {

// ------------------------------------------------------------------ TrafficAnalyzer
void TrafficAnalyzer::reset(double window_s, int floor_min) {
  window_ = window_s;
  floorMin_ = floor_min;
  first_ = 0.0;
  any_ = false;
  head_ = count_ = 0;
  for (int k = 0; k < MAX_FLOORS; k++) from_[k] = 0;
}

void TrafficAnalyzer::record(double time, int src) {   // `src` is a floor of the building
  if (!any_) { any_ = true; first_ = time; }
  if (count_ == MAX_CALLS) {                            // full: forget the oldest call
    from_[src_[head_]]--;
    head_ = (head_ + 1) % MAX_CALLS;
    count_--;
  }
  int i = (head_ + count_++) % MAX_CALLS;
  time_[i] = time;
  src_[i] = (uint8_t)(src - floorMin_);
  from_[src_[i]]++;
  expire(time);
}

void TrafficAnalyzer::expire(double now) {
  while (count_ && time_[head_] < now - window_) {
    from_[src_[head_]]--;
    head_ = (head_ + 1) % MAX_CALLS;
    count_--;
  }
}

double TrafficAnalyzer::callsPerMin(double now) {
  expire(now);
  double observed = now - first_;
  if (observed < 60.0) observed = 60.0;
  return 60.0 * count_ / (observed < window_ ? observed : window_);
}

int TrafficAnalyzer::callsFrom(int floor) const { return from_[floor - floorMin_]; }

// -------------------------------------------------------------------- ParkingPolicy
void ParkingPolicy::configure(const Params* params, int ncars, const int* floors, int nfloors, int lobby,
                              double lobby_prior, double uniform_prior, double unavailable_prob, double busy_weight,
                              double min_gain_s) {
  params_ = params; ncars_ = ncars; floors_ = floors; nfloors_ = nfloors; lobby_ = lobby;
  lobbyPrior_ = lobby_prior; uniformPrior_ = uniform_prior; busyWeight_ = busy_weight;
  minGainMs_ = rounded(1000.0 * min_gain_s);
  nshares_ = ncars < NEAREST_OTHERS + 1 ? ncars : NEAREST_OTHERS + 1;
  int32_t rest = 1000;
  for (int k = 0; k < nshares_ - 1; k++) {
    shares_[k] = rounded(1000.0 * (1.0 - unavailable_prob) * pow(unavailable_prob, k));
    rest -= shares_[k];
  }
  shares_[nshares_ - 1] = rest;
}

int32_t ParkingPolicy::travel(int car, int from, int to) const {
  const Params& p = params_[car];
  if (!p.serves(to)) return UNSERVED_MS;
  int d = from > to ? from - to : to - from;
  return d < p.nlegs ? p.leg_ms[d] : rounded(1000.0 * rest_to_rest_time(d, p.vmax, p.accel));
}

// Expected response time to the next call with `car` waiting on `floor`; stops early at `limit`.
int64_t ParkingPolicy::score(int car, int floor, int64_t limit) const {
  int64_t total = 0;
  const int last = nshares_ - 1;
  for (int g = 0; g < nfloors_ && total < limit; g++) {
    int32_t own = travel(car, floor, floors_[g]);
    const int32_t* near = near_[g];
    int64_t sum = 0;
    int k = 0;
    for (; k < last && near[k] < own; k++) sum += (int64_t)shares_[k] * near[k];
    sum += (int64_t)shares_[k] * own;
    for (; k < last; k++) sum += (int64_t)shares_[k + 1] * near[k];
    total += weights_[g] * sum;
  }
  return total;
}

bool ParkingPolicy::choose(int car, const Free* free, TrafficAnalyzer& calls, double now, int* out) {
  calls.expire(now);
  int32_t delay[MAX_CARS];   // share of a busy car's remaining work
  for (int j = 0; j < ncars_; j++) delay[j] = rounded(1000.0 * (busyWeight_ * free[j].seconds));
  int64_t all = 0;
  for (int k = 0; k < nfloors_; k++) {
    int g = floors_[k];
    double w = uniformPrior_;
    if (g == lobby_) w += lobbyPrior_;
    w += calls.callsFrom(g);
    weights_[k] = rounded(10.0 * w);
    all += weights_[k];
    int32_t* near = near_[k];
    int found = 0;
    for (int j = 0; j < ncars_; j++) {
      if (j == car) continue;
      int32_t ms = params_[j].serves(g) ? delay[j] + travel(j, free[j].floor, g) : UNSERVED_MS;
      int at = found < NEAREST_OTHERS ? found++ : NEAREST_OTHERS;
      while (at > 0 && near[at - 1] > ms) {
        if (at < NEAREST_OTHERS) near[at] = near[at - 1];
        at--;
      }
      if (at < NEAREST_OTHERS) near[at] = ms;
    }
  }
  const int here = free[car].floor;
  int64_t best = score(car, here, INT64_MAX) - (int64_t)minGainMs_ * 1000 * all;
  bool moves = false;
  for (int k = 0; k < nfloors_; k++) {   // ascending; the first of equal floors wins
    int f = floors_[k];
    if (f == here || !params_[car].serves(f)) continue;
    int64_t value = score(car, f, best);
    if (value < best) { best = value; *out = f; moves = true; }
  }
  return moves;
}

}  // namespace sed
