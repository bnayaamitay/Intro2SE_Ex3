// Digital twin of the building + contract allocator (C++ mirror of
// src/elevator_sim/dispatch/allocator.py, simulator.py (twin mode), elevator.py,
// traffic.py and kinematics.MotionProfile).
//
// The ESP32 receives only contract messages (config, Request, ElevatorState), keeps
// this internal model of every car, and answers each Request with a Response.
#pragma once
#include <stdint.h>

#include "planner.h"

namespace sed {

constexpr int TW_MAX_PAX = 128;      // passengers alive at once (slots are recycled)
constexpr int TW_MAX_STOPS = 256;    // stop slots (recycled)
constexpr int TW_MAX_EVENTS = 256;   // traffic analyzer window
constexpr int ID_LEN = 24;

enum PState { P_FREE = 0, P_WAITING, P_RIDING, P_DELIVERED, P_LEFT };

struct Settings {
  int mode = MODE_MARGINAL;
  bool round_robin = false;
  double w_wait = 1.0, w_ride = 1.0, fair_threshold = 60.0, fair_weight = 0.05, w_route_end = 0.5;
  bool monotone = false;
  bool parking = true;
  double idle_delay = 3.0, window = 600.0, lobby_prior = 1.0;
  double mean_weight = 75.0;
};

struct Profile {
  double x0 = 0, v0 = 0, target = 0, duration = 0;
  int nph = 0;
  double dur[4], px[4], pv[4], pa[4];
  void build(double x0, double v0, double target, double vmax, double accel);
  void stateAt(double t, double* x, double* v) const;
};

struct TPax {
  int state = P_FREE;
  int32_t pid = -1;
  double treq = 0, board = -1;
  int src = 0, dst = 0, car = -1;
  int pick = -1, drop = -1;   // stop slots
  uint32_t boardSeq = 0;      // boarding order (onboard iteration order)
};

struct TCar {
  char id[ID_LEN];
  // static (contract Elevator)
  double vmax, accel, t_open, t_close, board_mean;
  int capacity;
  // dynamic
  int phase = IDLE, floor = 0;
  int plan[MAX_PLAN];
  int nplan = 0;
  bool hasPark = false;
  int parkTarget = 0;
  double phaseStart = 0, phaseEnd = 1e300;
  bool moving = false;  // profile valid
  Profile prof;
  double profStart = 0;
  bool parkCheck = false;
  double parkCheckAt = 0;
  bool curStop = false;
  double curStopArrival = 0;
  // last report (floor, first queued floor or NONE)
  bool hasLast = false;
  int lastFloor = 0, lastQ0 = 0;
  bool lastQ0None = true;
};

// Capacity invariants the planner snapshot relies on (checked at compile time).
static_assert(MAX_PAX >= TW_MAX_PAX, "planner world must hold every live twin passenger");
static_assert(MAX_STOPS_TOTAL >= TW_MAX_STOPS, "planner world must hold every twin stop");
static_assert(MAX_REFS >= 2 * TW_MAX_PAX, "refs: pickup/dropoff or onboard/dropoff per passenger");

class Twin {
 public:
  bool configured = false;
  Settings settings;
  int ncars = 0;
  TCar cars[MAX_CARS];
  Params params[MAX_CARS];
  int floors[MAX_FLOORS];
  int nfloors = 0;
  int lobby = 0;
  double now = 0;
  uint32_t corrections = 0;

  // True when no passenger slot or fewer than two stop slots are free (new Requests are refused).
  bool full() const;
  void reset();
  // Contract: build cars from the parsed config (done by the protocol layer).
  void finishConfig();
  // Contract Request -> index of the chosen car (or -1). `trace`: per-car scores of this decision.
  int onRequest(const char* rid, double t, int src, int dst, CarScore* trace = nullptr);
  // Contract ElevatorState.
  void onState(int car, double t, int floor, const int* queue, int nq);

 private:
  TPax pax_[TW_MAX_PAX];
  int32_t nextPid_ = 0;
  uint32_t boardSeq_ = 0;
  bool stopUsed_[TW_MAX_STOPS] = {};
  int stopFloor_[TW_MAX_STOPS];
  int rr_ = 0;
  // traffic analyzer ring buffer
  double evT_[TW_MAX_EVENTS];
  int evSrc_[TW_MAX_EVENTS];
  int evHead_ = 0, evCount_ = 0;
  int parkTargets_[MAX_CARS];
  bool hasParkTarget_[MAX_CARS] = {};
  World world_;
  int worldIdx_[TW_MAX_PAX];   // pax slot -> world index

  // simulation
  double nextEventTime() const;
  void step();
  void advanceTo(double t);
  void position(const TCar& c, double t, double* x, double* v) const;
  int snapFloor(const TCar& c) const;
  // elevator state machine
  void onEvent(int ci);
  void onPlanChanged(int ci);
  void departOrOpen(int ci);
  void openDoors(int ci);
  void startMotion(int ci, int floor);
  void finishMotion(int ci);
  double exchange(int ci, int stop);
  void dropFromPlan(int ci, int pslot);
  void setPhase(TCar& c, int ph, double s, double e) { c.phase = ph; c.phaseStart = s; c.phaseEnd = e; }
  bool stopHasWork(int stop) const;
  // passengers / stops
  int newStop(int floor);
  void freeStop(int s);
  int freeStops() const;
  int freePaxSlot() const;
  int registerPax(double t, int src, int dst);
  int collect(int stop, bool pickups, int* out) const;   // sorted by pid
  int onboard(int ci, int* out) const;                   // in boarding order
  // planning
  void buildWorld();
  void admit(int ps, int ci);
  void insertPlan(int ci, int pos, int stop);
  void removePlan(int ci, int pos);
  // traffic + parking
  void record(double t, int src);
  void expire(double t);
  void onIdle(int ci);
  bool chooseParking(int ci, int* floorOut);
  void park(int ci, int floor);
  // reconcile
  bool reconcile(int ci, int floor, const int* q, int nq);
  bool reorder(int ci, const int* q, int nq);
  void finishStop(int ci);
  void sanitize(int ci);
};

}  // namespace sed
