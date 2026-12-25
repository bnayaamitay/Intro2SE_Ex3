// Smart elevator allocation core (Marginal-Cost Insertion) - portable C++.
//
// Line-by-line mirror of src/elevator_sim/dispatch/planner.py and kinematics.py.
// No heap allocation, no Arduino dependencies: the same file is compiled for the
// ESP32 firmware and for the host test binary (tools/host_dispatcher.cpp), which
// lets the Python test-suite prove that both implementations decide identically.
#pragma once
#include <stdint.h>

namespace sed {

constexpr int MAX_CARS = 16;
constexpr int MAX_PAX = 128;
constexpr int MAX_STOPS_TOTAL = 256;
constexpr int MAX_REFS = 3 * MAX_PAX;   // <= pickup + dropoff + onboard ref per passenger
constexpr int MAX_PLAN = 64;      // stops in one car's plan
constexpr int MAX_FLOORS = 128;   // floor span supported (min..min+127)

enum Phase { IDLE = 0, MOVING = 1, DOOR_OPENING = 2, DWELL = 3, DOOR_CLOSING = 4 };
enum Mode { MODE_MARGINAL = 0, MODE_SELFISH = 1, MODE_WAIT_ONLY = 2 };

struct Params {
  double floor_height = 3.5, vmax = 2.5, accel = 1.0;
  double t_open = 2.0, t_close = 2.5, t_board = 1.0, t_alight = 1.0, min_dwell = 2.0;
  int capacity = 13;
  double w_wait = 1.0, w_ride = 1.0, fair_threshold = 90.0, fair_weight = 0.0, w_route_end = 0.0;
  bool monotone = true;
  int floor_min = 0;              // served floors: bitmap over [floor_min, floor_min+MAX_FLOORS)
  bool served[MAX_FLOORS] = {};
  bool serves(int f) const { int k = f - floor_min; return k >= 0 && k < MAX_FLOORS && served[k]; }
};

struct Pax {
  int32_t pid;
  double treq;
  int src, dst;
  double tboard;   // < 0 while waiting
  int dir;         // +1 up / -1 down
};

struct Stop {
  int floor;
  uint16_t pk_off, npk, dr_off, ndr;   // slices of World::refs (indices into pax[])
};

struct Car {
  int id, phase, floor;
  double x, v, phase_start, phase_end;
  uint16_t on_off, non;   // onboard passengers: refs slice
  uint16_t st_off, nst;   // plan: stops slice
};

struct World {
  double now = 0;
  int ncars = 0, npax = 0, nstops = 0, nrefs = 0;
  Car cars[MAX_CARS];
  Pax pax[MAX_PAX];
  Stop stops[MAX_STOPS_TOTAL];
  uint16_t refs[MAX_REFS];
};

struct Result {
  bool ok = false;
  int car = -1, pidx = 0, didx = 0;
  bool pmerge = false, dmerge = false;
  double score = 0, marginal = 0, board = 0, arrival = 0;
  uint32_t evaluations = 0;
};

// What one car would cost for the new passenger (recorded only when a trace is asked for).
struct CarScore {
  bool feasible = false;   // false: cannot take the call, or not considered
  double score = 0, marginal = 0, board = 0, arrival = 0;
};

// Kinematics
double rest_to_rest_time(double distance, double vmax, double accel);
double travel_time(double x0, double v0, double target, double vmax, double accel);
int leg_directions(double x0, double v0, double target, double accel, int out[2]);

// Allocation: choose car + insertion for passenger index `newIdx`.
// `params[c]` is the model of car c (cars differ). `onlyCar` >= 0 restricts the search.
// `trace`, if given, receives one CarScore per car of `w`.
Result dispatch(const World& w, const Params* params, int newIdx, int mode, int onlyCar = -1,
                CarScore* trace = nullptr);

}  // namespace sed
