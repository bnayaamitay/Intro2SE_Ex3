// Keeping the twin in line with the ElevatorState reports of the real cars: the part of Twin that
// mirrors src/elevator_sim/dispatch/sync.py (the reasons for every rule are explained there).
#include <math.h>

#include "twin.h"

namespace sed {

static const double NEAR_FLOORS = 1.5;    // the twin is right about a car's place if it is at most this far off
static const int MIN_MISSED = 3;          // a silent car missed at least this many reports in a row ...
static const double QUIET_S = 20.0;       // ... for longer than this ...
static const double CHANCE = 0.01;        // ... which losing reports at the usual rate explains with less than this
static const double PAUSE_S = 60.0;       // a silent car is skipped this long, doubled after every probe ...
static const int MAX_DOUBLINGS = 5;       // ... up to 32 times
static const int MAX_VOTES = 3;

// ---------------------------------------------------------------------- silent cars
void Twin::expectReport(int ci) {   // TwinSync._expect
  Contact& c = cars[ci].contact;
  if (c.missed == 0) c.missedSince = now;
  c.missed++;
}

uint32_t Twin::silent() {   // TwinSync.silent, as a bit mask
  if (!received_) return 0;
  const int limit = missedLimit();
  uint32_t out = 0;
  for (int i = 0; i < ncars; i++) {
    Contact& c = cars[i].contact;
    if (c.missed < limit || !(now - c.missedSince > QUIET_S)) continue;
    if (!c.paused) pause(c);
    if (now < c.skipUntil) out |= 1u << i;
  }
  return out;
}

int Twin::missedLimit() const {
  double loss = 1.0 - (double)received_ / (double)expected_;
  int limit = MIN_MISSED;
  double chance = loss * loss * loss;
  while (chance > CHANCE && limit < 40) {
    chance *= loss;
    limit++;
  }
  return limit;
}

void Twin::pause(Contact& c) {
  int doublings = c.probes < MAX_DOUBLINGS ? c.probes : MAX_DOUBLINGS;
  c.paused = true;
  c.skipUntil = now + PAUSE_S * (1 << doublings);
}

void Twin::chosen(int ci) {
  Contact& c = cars[ci].contact;
  c.assignTime = now;
  if (c.paused) {
    c.probes++;
    pause(c);
  }
}

// -------------------------------------------------------------------------- reports
bool Twin::onState(int ci, double t, int floor, const int* q, int nq) {   // TwinAllocator.on_state
  afterReply();
  if (nq > freeStops_ + cars[ci].nplan) return false;
  if (report(ci, t, floor, q, nq)) corrections++;
  return true;
}

bool Twin::report(int ci, double t, int floor, const int* q, int nq) {   // TwinSync.report
  TCar& c = cars[ci];
  Contact& k = c.contact;
  if (t < (k.reportTime > k.assignTime ? k.reportTime : k.assignTime)) return false;
  advanceTo(t);
  const Contact last = k;
  k.hasLast = true;
  k.lastFloor = floor;
  k.lastQ0None = nq == 0;
  k.lastQ0 = nq ? q[0] : 0;
  k.reportTime = t;
  expected_ += k.missed > 1 ? (uint32_t)k.missed : 1u;
  received_++;
  k.missed = 0;
  k.paused = false;
  k.probes = 0;
  if (nq == 0) return noStops(ci, floor, last);
  if (last.hasLast && last.lastFloor == floor && last.lastQ0None && !near(c, floor)) vote(-1);
  bool changed = reconcile(ci, floor, q, nq, last);
  return relocate(ci, floor) || changed;
}

bool Twin::near(const TCar& c, int floor) const {
  double x, v;
  position(c, now, &x, &v);
  return fabs(x - floor) <= NEAR_FLOORS;
}

void Twin::vote(int v) {
  parkingVotes_ += v;
  if (parkingVotes_ > MAX_VOTES) parkingVotes_ = MAX_VOTES;
  if (parkingVotes_ < -MAX_VOTES) parkingVotes_ = -MAX_VOTES;
  autoPark_ = parkingVotes_ > 0;
}

bool Twin::noStops(int ci, int floor, const Contact& last) {   // TwinSync._no_stops
  TCar& c = cars[ci];
  bool changed = (c.nplan || in_door_phase(c.phase)) && reconcile(ci, floor, nullptr, 0, last);
  if (c.phase == MOVING && c.hasPark && c.profStart == now && fabs(c.prof.x0 - floor) <= NEAR_FLOORS)
    return changed;                       // the twin sent it off at this very moment, too
  const bool rests_here = c.phase == IDLE && c.floor == floor;
  if (last.hasLast && !last.lastQ0None) {                      // finished its last stop
    if (!rests_here) { clearPlan(ci); settle(c, floor); }
    if (settings.parking && autoPark_) { c.parkCheck = true; c.parkCheckAt = now + settings.idle_delay; }
    return changed || !rests_here;
  }
  if (!last.hasLast || floor != last.lastFloor) {              // first report, or arrived
    if (last.hasLast) vote(1);
    if (!rests_here) { clearPlan(ci); settle(c, floor); }
    return changed || !rests_here;
  }
  if (rests_here && c.phaseStart == now) return changed;       // the twin came to rest here right now, too
  if (!rests_here) {                                           // same floor again: it leaves now, or never left
    if (!near(c, floor)) vote(-1);
    clearPlan(ci);
    settle(c, floor);
  }
  bool parked = settings.parking && autoPark_ && tryPark(ci);
  return parked || changed || !rests_here;
}

bool Twin::relocate(int ci, int floor) {   // TwinSync._relocate
  TCar& c = cars[ci];
  if (!c.nplan) return false;
  if (c.phase == MOVING) {
    if (near(c, floor)) return false;
  } else if (c.phase != IDLE) {
    if (c.floor == floor) return false;
    finishStop(ci);
    if (!c.nplan) return true;
  }
  settle(c, floor);
  departOrOpen(ci);
  return true;
}

bool Twin::reconcile(int ci, int floor, const int* q, int nq, const Contact& last) {   // sync.reconcile
  TCar& c = cars[ci];
  const bool at_stop_before = last.hasLast && last.lastFloor == floor && !last.lastQ0None && last.lastQ0 == floor;
  bool changed = reorder(ci, q, nq);

  if (nq && q[0] != floor && at_stop_before) {                 // departure
    if (in_door_phase(c.phase) && c.floor == floor) {
      finishStop(ci);
      if (c.nplan) startMotion(ci, firstFloor(c));
      changed = true;
    } else if (c.phase == MOVING && c.moving && c.prof.x0 == (double)floor && c.prof.v0 == 0.0 &&
               c.profStart != now) {
      c.profStart = now;
      c.phaseStart = now;
      c.phaseEnd = now + c.prof.duration;
      changed = true;
    } else if (c.phase == IDLE && c.nplan) {
      c.floor = floor;
      startMotion(ci, firstFloor(c));
      changed = true;
    }
  } else if (!nq && at_stop_before) {                          // idle
    if (in_door_phase(c.phase) && c.floor == floor) {
      finishStop(ci);
      changed = true;
    }
    if (c.phase == IDLE && settings.parking && !c.nplan && c.parkCheck &&
        c.parkCheckAt != now + settings.idle_delay) {
      c.parkCheckAt = now + settings.idle_delay;
      changed = true;
    }
  } else if (nq && q[0] == floor) {                            // arrival?
    const bool heading = c.phase == MOVING && c.moving && c.prof.target == (double)floor;
    const bool there = c.phase != MOVING && c.floor == floor;
    if (!heading && !there) {
      c.moving = false;
      c.floor = floor;
      openDoors(ci);
      changed = true;
    } else if (there && c.phase == IDLE) {
      openDoors(ci);
      changed = true;
    }
  }
  if (c.phase == MOVING && c.nplan && c.moving && c.prof.target != (double)firstFloor(c)) {
    startMotion(ci, firstFloor(c));
    changed = true;
  }
  if (changed) sanitize(ci);
  return changed;
}

void Twin::finishStop(int ci) {   // sync._finish_stop: the real car already left
  TCar& c = cars[ci];
  if (c.phase == DOOR_OPENING && c.nplan) exchange(ci, c.first);
  if (c.nplan && firstFloor(c) == c.floor && !stopHasWork(c.first)) removeAfter(c, -1);
  setPhase(c, IDLE, now, NEVER);
  c.parkCheck = settings.parking && !c.nplan;
  if (c.parkCheck) c.parkCheckAt = now + settings.idle_delay;
}

void Twin::settle(TCar& c, int floor) {   // sync._rest_at, without touching the plan
  c.moving = false;
  c.floor = floor;
  c.hasPark = false;
  c.parkCheck = false;
  setPhase(c, IDLE, now, NEVER);
}

bool Twin::reorder(int ci, const int* q, int nq) {   // sync._reorder
  TCar& c = cars[ci];
  bool same = c.nplan == nq;
  for (int k = 0, s = c.first; same && k < nq; k++, s = stopNext_[s]) same = stopFloor_[s] == q[k];
  if (same) return false;
  if (in_door_phase(c.phase) && (nq == 0 || q[0] != firstFloor(c))) setPhase(c, IDLE, now, NEVER);
  const int from = c.phase == DWELL || c.phase == DOOR_CLOSING ? 1 : 0;   // nobody else moves at stop 0
  clearPlan(ci);
  for (int k = nq - 1; k >= 0; k--) insertStop(ci, 0, q[k]);
  const int first = from ? (nq ? stopNext_[c.first] : -1) : c.first;
  for (int k = 0; k < nlive_;) {
    const int before = nlive_;
    if (trip_[order_[k]].car == ci) attach(k, first);
    if (nlive_ == before) k++;
  }
  return true;
}

// Finds the stops of the live passenger order_[k] from stop slot `first` on (sync._attach).
void Twin::attach(int k, int first) {
  const int slot = order_[k];
  Trip& t = trip_[slot];
  auto find = [&](int s, int floor) {
    while (s >= 0 && stopFloor_[s] != floor) s = stopNext_[s];
    return s;
  };
  if (!t.riding) {
    int a = find(first, pax_[slot].src);
    int b = a >= 0 ? find(stopNext_[a], pax_[slot].dst) : -1;   // none here: none behind a later pickup, too
    if (b >= 0) {
      t.pick = (int16_t)a;
      t.drop = (int16_t)b;
      return;
    }
    boardNow(slot, t.car);
  }
  t.drop = (int16_t)find(first, pax_[slot].dst);
  if (t.drop < 0) release(k);
}

void Twin::sanitize(int ci) {   // sync._sanitize: keep the plan valid for the planner
  TCar& c = cars[ci];
  static bool seen[MAX_PAX];
  for (int k = 0; k < nlive_; k++) seen[order_[k]] = trip_[order_[k]].riding && trip_[order_[k]].car == ci;
  for (int s = c.first; s >= 0; s = stopNext_[s]) {
    for (int k = 0; k < nlive_; k++) if (trip_[order_[k]].pick == s) seen[order_[k]] = true;
    for (int k = 0; k < nlive_; k++) {
      Trip& t = trip_[order_[k]];
      if (t.drop != s) continue;
      if (seen[order_[k]]) seen[order_[k]] = false;
      else t.drop = -1;
    }
  }
  for (int k = 0; k < nlive_; k++) {   // people without a drop-off: add one at the end
    const int slot = order_[k];
    if (!seen[slot]) continue;
    const int last = c.nplan ? stopAt(c, c.nplan - 1) : -1;
    if (last >= 0 && stopFloor_[last] == pax_[slot].dst) trip_[slot].drop = (int16_t)last;
    else if (freeStops_) trip_[slot].drop = (int16_t)insertStop(ci, c.nplan, pax_[slot].dst);
  }
}

}  // namespace sed
