// Smart elevator allocation core (Marginal-Cost Insertion) - portable C++.
//
// Mirror of src/elevator_sim/dispatch/planner.py and kinematics.py: same decisions, and the same
// order of floating-point operations, so the results are equal bit for bit.
// No heap allocation, no Arduino dependencies: the same file is compiled for the ESP32 firmware
// and for the host test binary (firmware/host/host_dispatcher.cpp), which lets the Python
// test-suite prove that both implementations decide identically.
#pragma once
#include <stdint.h>

namespace sed {

constexpr int MAX_CARS = 16;
constexpr int MAX_PAX = 128;            // live passengers (Python: MAX_LIVE)
constexpr int MAX_STOPS = 320;          // stops of all cars: 2 per passenger, one in service per car, 48 spare
constexpr int MAX_FLOORS = 128;         // floor span supported (min..min+127)
constexpr int PICKUP_POSITIONS = 24;    // a pickup may only go into the last positions of a plan

enum Phase { IDLE = 0, MOVING = 1, DOOR_OPENING = 2, DWELL = 3, DOOR_CLOSING = 4 };
enum Mode { MODE_MARGINAL = 0, MODE_SELFISH = 1, MODE_WAIT_ONLY = 2 };

inline bool in_door_phase(int phase) { return phase == DOOR_OPENING || phase == DWELL || phase == DOOR_CLOSING; }

// Planning model of one car. Distances are in floors.
struct Params {
  double vmax = 1.0, accel = 1.0;
  double t_open = 0.0, t_close = 0.0, t_board = 1.0, t_alight = 1.0, min_dwell = 0.0;
  int capacity = 1;                     // people to plan for (safe capacity)
  double w_wait = 1.0, w_ride = 1.0, fair_threshold = 60.0, fair_weight = 0.0;
  bool monotone = false;
  int floor_min = 0;                    // served floors: bitmap over [floor_min, floor_min + MAX_FLOORS)
  uint32_t served[MAX_FLOORS / 32] = {};
  const double* leg_s = nullptr;        // rest-to-rest seconds by distance (`nlegs` entries, may be shared)
  const int32_t* leg_ms = nullptr;      // the same in rounded milliseconds
  int nlegs = 0;

  bool serves(int f) const {
    int k = f - floor_min;
    return k >= 0 && k < MAX_FLOORS && (served[k >> 5] >> (k & 31) & 1u);
  }
  void serve(int f) { served[(f - floor_min) >> 5] |= 1u << ((f - floor_min) & 31); }
};

struct Pax {
  double treq = 0;
  double tboard = -1;                   // < 0 while waiting
  int src = 0, dst = 0;
};

struct Stop {
  int floor;
  uint16_t pk_off, dr_off;              // slices of World::refs (indices into World::pax), sorted by age
  uint8_t npk, ndr;
};

struct Car {
  int phase, floor;
  double x, v, phase_start, phase_end;
  uint16_t st_off, nst;                 // plan: slice of World::stops
  uint16_t on_off;                      // onboard passengers: slice of World::refs, in boarding order
  uint8_t non;
};

// Snapshot of the building at one moment (Python: BuildingView).
struct World {
  double now = 0;
  int ncars = 0;
  const Pax* pax = nullptr;
  Car cars[MAX_CARS];
  Stop stops[MAX_STOPS];
  uint8_t refs[2 * MAX_PAX];            // pickup + drop-off, or onboard + drop-off, per passenger
};

struct Result {
  bool ok = false;
  int car = -1, pidx = 0, didx = 0;     // didx counts in the plan after the pickup insertion
  bool pmerge = false, dmerge = false;
  double score = 0, marginal = 0, board = 0, arrival = 0;
};

// What one car would cost for the new passenger (recorded only when a trace is asked for).
struct CarScore {
  bool feasible = false;                // false: cannot take the call, or not considered
  double score = 0, marginal = 0, board = 0, arrival = 0;
};

// Kinematics
double rest_to_rest_time(double distance, double vmax, double accel);
double travel_time(double x0, double v0, double target, double vmax, double accel);
int leg_directions(double x0, double v0, double target, double accel, int out[2]);
int32_t rounded(double value);          // nearest integer, halves up

// Allocation: choose car + insertion for passenger index `newIdx`; ties -> lower car index.
// `params[c]` is the model of car c. `mu` is the look-ahead weight (cost per second of route), `skip` a
// bit mask of cars that must not be used, `onlyCar` >= 0 restricts the search to one car.
// `trace`, if given, receives one CarScore per car of `w`.
// Not reentrant: the working memory is static (the board's stack is small).
Result dispatch(const World& w, const Params* params, int newIdx, int mode, double mu, uint32_t skip,
                int onlyCar = -1, CarScore* trace = nullptr);

// When car `c` has finished its plan and closed its doors.
double plan_end_time(const World& w, int c, const Params& p);

}  // namespace sed
