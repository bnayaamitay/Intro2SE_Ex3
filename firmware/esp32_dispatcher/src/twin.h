// Digital twin of the building + contract allocator (C++ mirror of
// src/elevator_sim/dispatch/allocator.py and sync.py, simulator.py (twin mode), elevator.py
// and kinematics.MotionProfile).
//
// The ESP32 receives only contract messages (config, Request, ElevatorState), keeps
// this internal model of every car, and answers each Request with a Response.
#pragma once
#include <stdint.h>

#include "planner.h"
#include "traffic.h"

namespace sed {

constexpr int LEG_POOL = 512;        // rest-to-rest times, shared by cars of equal speed (more: computed directly)
constexpr int MAX_REPARK = 8;        // cars whose parking floor is decided again after one call
constexpr int ID_LEN = 24;
constexpr double NEVER = 1e300;

struct Settings {
  int mode = MODE_MARGINAL;
  bool round_robin = false;
  double w_wait = 1.0, w_ride = 1.0, fair_threshold = 60.0, fair_weight = 0.05;
  double w_route_end = 0.1, w_route_end_load = 0.2;
  bool monotone = false;
  bool parking = true;
  double idle_delay = 0.0, window = 600.0, lobby_prior = 1.0, uniform_prior = 0.2;
  double unavailable_prob = 0.3, busy_weight = 0.5, min_gain = 0.2;
  double mean_weight = 75.0;
};

// Python: kinematics.MotionProfile.
struct Profile {
  double x0 = 0, v0 = 0, target = 0, duration = 0;
  int nph = 0;
  double dur[4], px[4], pv[4], pa[4];
  void build(double x0, double v0, double target, double vmax, double accel);
  void stateAt(double t, double* x, double* v) const;
};

// How a live passenger is linked to the plans (times and floors are in planner Pax).
struct Trip {
  bool riding = false;
  int8_t car = -1;
  int16_t pick = -1, drop = -1;      // stop slots
  uint32_t boardSeq = 0;             // boarding order
};

// Python: sync._Contact, what is known about the reports of one car.
struct Contact {
  bool hasLast = false;              // previous report: floor and first queued floor
  int lastFloor = 0, lastQ0 = 0;
  bool lastQ0None = true;
  double reportTime = -1.0, assignTime = -1.0;
  int missed = 0;                    // expected reports in a row that did not come
  double missedSince = 0.0;
  bool paused = false;               // silent: gets no calls before `skipUntil`
  double skipUntil = 0.0;
  int probes = 0;                    // calls given to the silent car, without an answer
};

struct TCar {
  char id[ID_LEN];
  // static (contract Elevator)
  double vmax, accel, t_open, t_close, board_mean;
  int capacity;                      // people that physically fit (the planner uses Params::capacity)
  // dynamic
  int phase = IDLE, floor = 0;
  int16_t first = -1, nplan = 0;     // plan: linked list of stop slots
  bool hasPark = false;
  int parkTarget = 0;
  double phaseStart = 0, phaseEnd = NEVER;
  bool moving = false;               // profile valid
  Profile prof;
  double profStart = 0;
  bool parkCheck = false;
  double parkCheckAt = 0;
  Contact contact;
};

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

  void reset();
  // Contract: build the cars from the parsed config (filled in by the protocol layer).
  void finishConfig();
  // Contract Request -> index of the chosen car, or -1 if none serves both floors.
  // `trace`: per-car scores of this decision (one per car).
  int onRequest(double t, int src, int dst, CarScore* trace = nullptr);
  // Decides again where the free cars wait. Call it when the answer is sent; it uses the simulated
  // time of the request. (If the caller did not, the next message does it first.)
  void afterReply();
  // Contract ElevatorState. False: the queue does not fit in the stop table, the report is ignored.
  bool onState(int car, double t, int floor, const int* queue, int nq);

 private:
  // passengers: order_[0..nlive_) are the live slots by age, the rest of order_ are free slots
  Pax pax_[MAX_PAX];
  Trip trip_[MAX_PAX];
  uint8_t order_[MAX_PAX];
  int nlive_ = 0;
  uint32_t boardSeq_ = 0;
  // stop table: used slots are linked per car, free slots from freeStop_
  int stopFloor_[MAX_STOPS];
  int16_t stopNext_[MAX_STOPS];
  int freeFirst_ = -1, freeStops_ = 0;
  int rr_ = 0;
  int repark_ = -1;                  // car assigned by the last request, while afterReply is due
  bool autoPark_ = true;             // off: the real building does not park its cars
  int parkingVotes_ = 1;
  uint32_t expected_ = 0, received_ = 0;
  TrafficAnalyzer traffic_;
  ParkingPolicy parking_;
  double legS_[LEG_POOL];
  int32_t legMs_[LEG_POOL];
  World world_;
  Free free_[MAX_CARS];

  void buildLegs();
  // simulation
  static double eventTime(const TCar& c);
  bool step(double until);
  void advanceTo(double t);
  void position(const TCar& c, double t, double* x, double* v) const;
  // elevator state machine
  void onEvent(int ci);
  void onPlanChanged(int ci);
  void departOrOpen(int ci);
  void openDoors(int ci);
  void startMotion(int ci, int floor);
  void finishMotion(int ci);
  void park(int ci, int floor);
  double exchange(int ci, int stop);
  void dropFromPlan(int ci, int slot);
  void setPhase(TCar& c, int ph, double s, double e) { c.phase = ph; c.phaseStart = s; c.phaseEnd = e; }
  int firstFloor(const TCar& c) const { return stopFloor_[c.first]; }
  // stops
  int insertStop(int ci, int pos, int floor);
  int stopAt(const TCar& c, int pos) const;
  void removeAfter(TCar& c, int prev);     // the stop behind slot `prev` (-1: the first one)
  void clearPlan(int ci);
  bool stopHasWork(int stop) const;
  // passengers
  int registerPax(double t, int src, int dst);
  void release(int k);                     // the live passenger order_[k] is finished
  void boardNow(int slot, int ci);
  // planning
  void buildWorld();
  void admit(int slot, const Result& r);
  double lookAheadWeight();
  uint32_t candidates(int src, int dst);
  int firstToFinish(uint32_t cars);
  // parking
  void findFree();
  bool tryPark(int ci);
  bool parkBetter(int ci);
  // TwinSync (sync.cpp)
  void expectReport(int ci);
  uint32_t silent();
  int missedLimit() const;
  void pause(Contact& c);
  void chosen(int ci);
  bool report(int ci, double t, int floor, const int* q, int nq);
  bool near(const TCar& c, int floor) const;
  void vote(int v);
  bool noStops(int ci, int floor, const Contact& last);
  bool relocate(int ci, int floor);
  bool reconcile(int ci, int floor, const int* q, int nq, const Contact& last);
  bool reorder(int ci, const int* q, int nq);
  void attach(int k, int firstStop);
  void finishStop(int ci);
  void settle(TCar& c, int floor);
  void sanitize(int ci);
};

}  // namespace sed
