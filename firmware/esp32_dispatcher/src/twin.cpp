// See twin.h. Every function mirrors its Python counterpart (named in comments);
// keep the arithmetic order identical so both twins stay bit-for-bit equal.
#include "twin.h"

#include <math.h>
#include <string.h>

namespace sed {

static const double INF = 1e300;
static const double EPSK = 1e-9;

// ------------------------------------------------------------- kinematics.MotionProfile
void Profile::build(double x0_, double v0_, double target_, double vmax, double a) {
  x0 = x0_; v0 = v0_; target = target_; nph = 0;
  double x = x0, v = v0;
  double dx = target - x;
  if (fabs(v) > EPSK) {
    double s = dx > 0 ? 1.0 : -1.0;
    double u = v * s, d = fabs(dx);
    if (!(u > 0 && u * u / (2 * a) <= d + EPSK)) {
      double tb = fabs(v) / a;
      dur[nph] = tb; px[nph] = x; pv[nph] = v; pa[nph] = -copysign(a, v); nph++;
      x = x + copysign(v * v / (2.0 * a), v);   // stopping_position
      v = 0.0;
    }
  }
  dx = target - x;
  double d = fabs(dx);
  if (!(d <= EPSK && fabs(v) <= EPSK)) {
    double s = dx > 0 ? 1.0 : -1.0;
    double u = v * s;
    if (u < 0.0) u = 0.0;
    double vp = sqrt(a * d + u * u / 2.0);
    if (vp <= vmax) {
      double t1 = (vp - u) / a;
      dur[nph] = t1; px[nph] = x; pv[nph] = u * s; pa[nph] = a * s; nph++;
      double x1 = x + s * (u * t1 + 0.5 * a * t1 * t1);
      dur[nph] = vp / a; px[nph] = x1; pv[nph] = vp * s; pa[nph] = -a * s; nph++;
    } else {
      double t1 = (vmax - u) / a;
      double d_acc = (vmax * vmax - u * u) / (2 * a);
      double d_dec = vmax * vmax / (2 * a);
      double t2 = (d - d_acc - d_dec) / vmax;
      dur[nph] = t1; px[nph] = x; pv[nph] = u * s; pa[nph] = a * s; nph++;
      double x1 = x + s * d_acc;
      dur[nph] = t2; px[nph] = x1; pv[nph] = vmax * s; pa[nph] = 0.0; nph++;
      dur[nph] = vmax / a; px[nph] = x1 + s * vmax * t2; pv[nph] = vmax * s; pa[nph] = -a * s; nph++;
    }
  }
  duration = travel_time(x0, v0, target, vmax, a);
}

void Profile::stateAt(double t, double* x, double* v) const {
  if (t <= 0) { *x = x0; *v = v0; return; }
  for (int i = 0; i < nph; i++) {
    if (t <= dur[i]) {
      *x = px[i] + pv[i] * t + 0.5 * pa[i] * t * t;
      *v = pv[i] + pa[i] * t;
      return;
    }
    t -= dur[i];
  }
  *x = target; *v = 0.0;
}

// ----------------------------------------------------------------------------- setup
void Twin::reset() {
  for (int i = 0; i < TW_MAX_PAX; i++) pax_[i] = TPax();
  for (int i = 0; i < TW_MAX_STOPS; i++) stopUsed_[i] = false;
  for (int i = 0; i < MAX_CARS; i++) hasParkTarget_[i] = false;
  nextPid_ = 0; boardSeq_ = 0; rr_ = 0; evHead_ = evCount_ = 0; now = 0; corrections = 0;
}

void Twin::finishConfig() {
  for (int i = 0; i < ncars; i++) {
    Params& p = params[i];
    TCar& c = cars[i];
    p.floor_height = 1.0; p.vmax = c.vmax; p.accel = c.accel;
    p.t_open = c.t_open; p.t_close = c.t_close; p.t_board = c.board_mean; p.t_alight = c.board_mean;
    p.min_dwell = 0.0; p.capacity = c.capacity;
    p.w_wait = settings.w_wait; p.w_ride = settings.w_ride; p.fair_threshold = settings.fair_threshold;
    p.fair_weight = settings.fair_weight; p.w_route_end = settings.w_route_end; p.monotone = settings.monotone;
    c.phase = IDLE; c.nplan = 0; c.hasPark = false; c.phaseStart = 0; c.phaseEnd = INF;
    c.moving = false; c.parkCheck = false; c.curStop = false; c.hasLast = false;
  }
  configured = true;
}

// ----------------------------------------------------------------------- stops / pax
int Twin::newStop(int floor) {
  for (int s = 0; s < TW_MAX_STOPS; s++)
    if (!stopUsed_[s]) { stopUsed_[s] = true; stopFloor_[s] = floor; return s; }
  return -1;
}
int Twin::freeStops() const {
  int n = 0;
  for (int s = 0; s < TW_MAX_STOPS; s++) n += !stopUsed_[s];
  return n;
}
void Twin::freeStop(int s) { if (s >= 0) stopUsed_[s] = false; }

int Twin::freePaxSlot() const {
  for (int i = 0; i < TW_MAX_PAX; i++)
    if (pax_[i].state == P_FREE || pax_[i].state == P_DELIVERED || pax_[i].state == P_LEFT) return i;
  return -1;
}

bool Twin::full() const { return freePaxSlot() < 0 || freeStops() < 2; }

int Twin::registerPax(double t, int src, int dst) {   // Simulation.register
  if (full()) return -1;   // table full: the request is refused, nothing is overwritten
  int slot = freePaxSlot();
  TPax& p = pax_[slot];
  p = TPax();
  p.state = P_WAITING; p.pid = nextPid_++; p.treq = t; p.src = src; p.dst = dst;
  record(t, src);
  return slot;
}

int Twin::collect(int stop, bool pickups, int* out) const {
  int n = 0;
  for (int i = 0; i < TW_MAX_PAX; i++) {
    const TPax& p = pax_[i];
    if (pickups ? (p.state == P_WAITING && p.pick == stop)
                : ((p.state == P_WAITING || p.state == P_RIDING) && p.drop == stop))
      out[n++] = i;
  }
  for (int a = 1; a < n; a++)   // sort by pid (insertion sort, lists are short)
    for (int b = a; b > 0 && pax_[out[b]].pid < pax_[out[b - 1]].pid; b--) {
      int t = out[b]; out[b] = out[b - 1]; out[b - 1] = t;
    }
  return n;
}

int Twin::onboard(int ci, int* out) const {
  int n = 0;
  for (int i = 0; i < TW_MAX_PAX; i++)
    if (pax_[i].state == P_RIDING && pax_[i].car == ci) out[n++] = i;
  for (int a = 1; a < n; a++)
    for (int b = a; b > 0 && pax_[out[b]].boardSeq < pax_[out[b - 1]].boardSeq; b--) {
      int t = out[b]; out[b] = out[b - 1]; out[b - 1] = t;
    }
  return n;
}

bool Twin::stopHasWork(int stop) const {
  for (int i = 0; i < TW_MAX_PAX; i++) {
    const TPax& p = pax_[i];
    if (p.state == P_WAITING && (p.pick == stop || p.drop == stop)) return true;
    if (p.state == P_RIDING && p.drop == stop) return true;
  }
  return false;
}

void Twin::insertPlan(int ci, int pos, int stop) {
  TCar& c = cars[ci];
  for (int k = c.nplan; k > pos; k--) c.plan[k] = c.plan[k - 1];
  c.plan[pos] = stop;
  c.nplan++;
}
void Twin::removePlan(int ci, int pos) {
  TCar& c = cars[ci];
  for (int k = pos; k + 1 < c.nplan; k++) c.plan[k] = c.plan[k + 1];
  c.nplan--;
}

// ------------------------------------------------------------------------ elevator
void Twin::position(const TCar& c, double t, double* x, double* v) const {   // Elevator.position
  if (c.phase == MOVING && c.moving) { c.prof.stateAt(t - c.profStart, x, v); return; }
  *x = (double)c.floor; *v = 0.0;
}

int Twin::snapFloor(const TCar& c) const {
  if (c.phase != MOVING) return c.floor;
  double x, v;
  position(c, now, &x, &v);
  return (int)nearbyint(x);   // Python round(): half to even
}

void Twin::startMotion(int ci, int floor) {   // Elevator._start_motion
  TCar& c = cars[ci];
  double x, v;
  position(c, now, &x, &v);
  c.prof.build(x, v, (double)floor, c.vmax, c.accel);
  c.moving = true;
  c.profStart = now;
  setPhase(c, MOVING, now, now + c.prof.duration);
}

void Twin::finishMotion(int ci) {
  TCar& c = cars[ci];
  c.floor = (int)nearbyint(c.prof.target);
  c.moving = false;
}

void Twin::openDoors(int ci) {
  TCar& c = cars[ci];
  c.curStop = true;
  c.curStopArrival = now;
  setPhase(c, DOOR_OPENING, now, now + c.t_open);
}

void Twin::departOrOpen(int ci) {
  TCar& c = cars[ci];
  if (stopFloor_[c.plan[0]] == c.floor) openDoors(ci);
  else startMotion(ci, stopFloor_[c.plan[0]]);
}

void Twin::dropFromPlan(int ci, int ps) {   // Elevator._drop_from_plan
  TCar& c = cars[ci];
  pax_[ps].drop = -1;
  int k = 1;
  while (k < c.nplan) {
    if (!stopHasWork(c.plan[k])) { freeStop(c.plan[k]); removePlan(ci, k); }
    else k++;
  }
}

double Twin::exchange(int ci, int stop) {   // Elevator._exchange (twin: mean times, no weight)
  TCar& c = cars[ci];
  int list[TW_MAX_PAX];
  double busy = 0.0;
  int n = collect(stop, false, list);
  for (int k = 0; k < n; k++) {
    TPax& p = pax_[list[k]];
    if (p.state != P_RIDING) continue;   // (cannot happen in a valid plan)
    p.state = P_DELIVERED;
    busy += c.board_mean;
  }
  n = collect(stop, true, list);
  for (int k = 0; k < n; k++) {
    TPax& p = pax_[list[k]];
    int riding = 0;
    for (int i = 0; i < TW_MAX_PAX; i++) riding += pax_[i].state == P_RIDING && pax_[i].car == ci;
    if (riding >= c.capacity) {
      p.state = P_LEFT;
      dropFromPlan(ci, list[k]);
      continue;
    }
    p.state = P_RIDING; p.board = now; p.car = ci; p.pick = -1; p.boardSeq = ++boardSeq_;
    busy += c.board_mean;
  }
  return busy;
}

void Twin::onPlanChanged(int ci) {   // Elevator._on_plan_changed
  TCar& c = cars[ci];
  if (c.phase == IDLE) {
    if (c.nplan) departOrOpen(ci);
  } else if (c.phase == MOVING) {
    bool has = c.nplan > 0 || c.hasPark;
    int target = c.nplan ? stopFloor_[c.plan[0]] : c.parkTarget;
    if (has && (!c.moving || (double)target != c.prof.target)) startMotion(ci, target);
  } else if (c.phase == DWELL) {
    if (stopHasWork(c.plan[0])) c.phaseEnd += exchange(ci, c.plan[0]);
  } else if (c.phase == DOOR_CLOSING) {
    if (stopHasWork(c.plan[0])) {
      double frac = 1.0;
      if (c.t_close > 0) { frac = (now - c.phaseStart) / c.t_close; if (frac > 1.0) frac = 1.0; }
      setPhase(c, DOOR_OPENING, now, now + frac * c.t_open);
    }
  }
}

void Twin::onEvent(int ci) {   // Elevator.on_event
  TCar& c = cars[ci];
  if (c.phase == IDLE) {
    c.parkCheck = false;
    onIdle(ci);
  } else if (c.phase == MOVING) {
    finishMotion(ci);
    if (c.nplan && stopFloor_[c.plan[0]] == c.floor) {
      openDoors(ci);
    } else {
      c.hasPark = false;
      setPhase(c, IDLE, now, INF);
    }
  } else if (c.phase == DOOR_OPENING) {
    double dwell = exchange(ci, c.plan[0]);
    setPhase(c, DWELL, now, now + dwell);
  } else if (c.phase == DWELL) {
    setPhase(c, DOOR_CLOSING, now, now + c.t_close + 0.0);
  } else if (c.phase == DOOR_CLOSING) {
    freeStop(c.plan[0]);
    removePlan(ci, 0);
    c.curStop = false;
    if (c.nplan) {
      departOrOpen(ci);
    } else {
      setPhase(c, IDLE, now, INF);
      if (settings.parking) { c.parkCheck = true; c.parkCheckAt = now + settings.idle_delay; }
    }
  }
}

// ---------------------------------------------------------------------- simulation
double Twin::nextEventTime() const {
  double t = INF;
  for (int i = 0; i < ncars; i++) {
    const TCar& c = cars[i];
    double e = c.phase == IDLE ? (c.parkCheck ? c.parkCheckAt : INF) : c.phaseEnd;
    if (e < t) t = e;
  }
  return t;
}

void Twin::step() {   // Simulation.step (car events only)
  int best = -1;
  double bt = INF;
  for (int i = 0; i < ncars; i++) {
    const TCar& c = cars[i];
    double e = c.phase == IDLE ? (c.parkCheck ? c.parkCheckAt : INF) : c.phaseEnd;
    if (e < bt) { bt = e; best = i; }
  }
  if (best < 0) return;
  if (bt > now) now = bt;
  onEvent(best);
}

void Twin::advanceTo(double t) {
  while (nextEventTime() <= t) step();
  if (t > now) now = t;
}

// ------------------------------------------------------------------------ planning
void Twin::buildWorld() {   // Simulation.view() -> planner World
  World& w = world_;
  w.now = now; w.npax = 0; w.nstops = 0; w.nrefs = 0; w.ncars = ncars;
  for (int i = 0; i < TW_MAX_PAX; i++) {
    worldIdx_[i] = -1;
    const TPax& p = pax_[i];
    if (p.state != P_WAITING && p.state != P_RIDING) continue;
    Pax& x = w.pax[w.npax];
    x.pid = p.pid; x.treq = p.treq; x.src = p.src; x.dst = p.dst;
    x.tboard = p.state == P_RIDING ? p.board : -1.0;
    x.dir = p.dst > p.src ? 1 : -1;
    worldIdx_[i] = w.npax++;
  }
  int list[TW_MAX_PAX];
  for (int ci = 0; ci < ncars; ci++) {
    const TCar& c = cars[ci];
    Car& k = w.cars[ci];
    k.id = ci; k.phase = c.phase; k.floor = snapFloor(c);
    position(c, now, &k.x, &k.v);
    k.phase_start = c.phaseStart; k.phase_end = c.phaseEnd;
    int n = onboard(ci, list);
    k.on_off = (uint16_t)w.nrefs; k.non = (uint16_t)n;
    for (int j = 0; j < n; j++) w.refs[w.nrefs++] = (uint16_t)worldIdx_[list[j]];
    k.st_off = (uint16_t)w.nstops; k.nst = (uint16_t)c.nplan;
    for (int s = 0; s < c.nplan; s++) {
      Stop& st = w.stops[w.nstops++];
      st.floor = stopFloor_[c.plan[s]];
      n = collect(c.plan[s], true, list);
      st.pk_off = (uint16_t)w.nrefs; st.npk = (uint16_t)n;
      for (int j = 0; j < n; j++) w.refs[w.nrefs++] = (uint16_t)worldIdx_[list[j]];
      n = collect(c.plan[s], false, list);
      st.dr_off = (uint16_t)w.nrefs; st.ndr = (uint16_t)n;
      for (int j = 0; j < n; j++) w.refs[w.nrefs++] = (uint16_t)worldIdx_[list[j]];
    }
  }
}

void Twin::admit(int ps, int ci) {   // Simulation.admit (car controller, twin mode)
  buildWorld();
  Result r = dispatch(world_, params, worldIdx_[ps], MODE_MARGINAL, ci);
  if (!r.ok) return;
  TPax& p = pax_[ps];
  p.car = ci;
  hasParkTarget_[ci] = false;
  TCar& c = cars[ci];
  // apply_insertion
  if (r.pmerge) {
    p.pick = c.plan[r.pidx];
  } else {
    int s = newStop(p.src);
    insertPlan(ci, r.pidx, s);
    p.pick = s;
  }
  if (r.dmerge) {
    p.drop = c.plan[r.didx];
  } else {
    int s = newStop(p.dst);
    insertPlan(ci, r.didx, s);
    p.drop = s;
  }
  c.hasPark = false;
  c.parkCheck = false;
  onPlanChanged(ci);
}

int Twin::onRequest(const char* rid, double t, int src, int dst, CarScore* trace) {   // TwinAllocator.on_request
  (void)rid;
  advanceTo(t);
  int ps = registerPax(t, src, dst);
  if (ps < 0) return -1;
  buildWorld();
  int only = -1;
  if (settings.round_robin) {
    int eligible[MAX_CARS], ne = 0;
    for (int i = 0; i < ncars; i++)
      if (params[i].serves(src) && params[i].serves(dst)) eligible[ne++] = i;
    if (ne == 0) { pax_[ps].state = P_LEFT; return -1; }   // release the slot of a refused request
    only = eligible[rr_ % ne];
    rr_++;
  }
  Result r = dispatch(world_, params, worldIdx_[ps], settings.mode, only, trace);
  if (!r.ok) { pax_[ps].state = P_LEFT; return -1; }
  admit(ps, r.car);
  return r.car;
}

// ----------------------------------------------------------------- traffic/parking
void Twin::record(double t, int src) {   // TrafficAnalyzer.record
  int idx = (evHead_ + evCount_) % TW_MAX_EVENTS;
  if (evCount_ == TW_MAX_EVENTS) { evHead_ = (evHead_ + 1) % TW_MAX_EVENTS; evCount_--; }
  evT_[idx] = t; evSrc_[idx] = src; evCount_++;
  expire(t);
}

void Twin::expire(double t) {
  while (evCount_ && evT_[evHead_] < t - settings.window) {
    evHead_ = (evHead_ + 1) % TW_MAX_EVENTS;
    evCount_--;
  }
}

bool Twin::chooseParking(int ci, int* out) {   // ParkingPolicy.choose
  expire(now);
  double w[MAX_FLOORS];
  for (int k = 0; k < nfloors; k++) w[k] = 0.01;
  for (int k = 0; k < nfloors; k++) if (floors[k] == lobby) w[k] += settings.lobby_prior;
  for (int e = 0; e < evCount_; e++) {
    int src = evSrc_[(evHead_ + e) % TW_MAX_EVENTS];
    for (int k = 0; k < nfloors; k++) if (floors[k] == src) w[k] += 1.0;
  }
  int others[MAX_CARS], no = 0;
  for (int i = 0; i < ncars; i++) {
    if (i == ci) continue;
    const TCar& c = cars[i];
    if (c.nplan) others[no++] = stopFloor_[c.plan[c.nplan - 1]];
    else others[no++] = hasParkTarget_[i] ? parkTargets_[i] : snapFloor(c);
  }
  int carFloor = snapFloor(cars[ci]);
  bool found = false;
  int best = 0;
  double bestSc = 0.0;
  const Params& p = params[ci];
  for (int k = 0; k < nfloors; k++) {   // candidates = served floors ascending
    int f = floors[k];
    if (!p.serves(f)) continue;
    double total = 0.0;
    for (int g = 0; g < nfloors; g++) {
      int d = floors[g] - f; if (d < 0) d = -d;
      for (int o = 0; o < no; o++) { int e = floors[g] - others[o]; if (e < 0) e = -e; if (e < d) d = e; }
      total += w[g] * d;
    }
    int dfb = f - carFloor; if (dfb < 0) dfb = -dfb;
    int dbb = best - carFloor; if (dbb < 0) dbb = -dbb;
    if (!found || total < bestSc - 1e-9 || (total <= bestSc + 1e-9 && dfb < dbb)) {
      found = true; best = f; bestSc = total;
    }
  }
  if (!found || best == carFloor) return false;
  *out = best;
  return true;
}

void Twin::park(int ci, int floor) {   // Elevator.park
  TCar& c = cars[ci];
  if (c.nplan || c.phase != IDLE) return;
  c.parkCheck = false;
  if (floor == c.floor) return;
  c.hasPark = true;
  c.parkTarget = floor;
  startMotion(ci, floor);
}

void Twin::onIdle(int ci) {   // Simulation.on_idle
  hasParkTarget_[ci] = false;
  int f;
  if (chooseParking(ci, &f)) {
    hasParkTarget_[ci] = true;
    parkTargets_[ci] = f;
    park(ci, f);
  }
}

// ----------------------------------------------------------------------- reconcile
bool Twin::reorder(int ci, const int* q, int nq) {   // allocator._reorder
  TCar& c = cars[ci];
  bool same = c.nplan == nq;
  for (int k = 0; same && k < nq; k++) same = stopFloor_[c.plan[k]] == q[k];
  if (same) return false;
  int old[MAX_PLAN], nold = c.nplan;
  for (int k = 0; k < nold; k++) old[k] = c.plan[k];
  bool used[MAX_PLAN] = {};
  int fresh[MAX_PLAN];
  int nn = 0;
  for (int j = 0; j < nq && nn < MAX_PLAN; j++) {
    int found = -1;
    for (int k = 0; k < nold; k++) if (!used[k] && stopFloor_[old[k]] == q[j]) { found = k; break; }
    if (found < 0) {
      int s = newStop(q[j]);
      if (s < 0) break;   // stop table full: keep the part of the queue that fits
      fresh[nn++] = s;
    } else {
      used[found] = true;
      fresh[nn++] = old[found];
    }
  }
  int list[TW_MAX_PAX];
  for (int k = 0; k < nold; k++) {
    if (used[k]) continue;
    int n = collect(old[k], true, list);
    for (int j = 0; j < n; j++) {
      TPax& p = pax_[list[j]];
      p.state = P_RIDING; p.board = now; p.car = ci; p.pick = -1; p.boardSeq = ++boardSeq_;
    }
    n = collect(old[k], false, list);
    for (int j = 0; j < n; j++) pax_[list[j]].state = P_DELIVERED;
  }
  bool door = c.phase == DOOR_OPENING || c.phase == DWELL || c.phase == DOOR_CLOSING;
  if (door && nold > 0 && (nn == 0 || fresh[0] != old[0])) {
    c.curStop = false;
    setPhase(c, IDLE, now, INF);
  }
  for (int k = 0; k < nold; k++) if (!used[k]) freeStop(old[k]);
  for (int k = 0; k < nn; k++) c.plan[k] = fresh[k];
  c.nplan = nn;
  return true;
}

void Twin::finishStop(int ci) {   // allocator._finish_stop
  TCar& c = cars[ci];
  if (c.phase == DOOR_OPENING && c.nplan) exchange(ci, c.plan[0]);
  if (c.nplan && stopFloor_[c.plan[0]] == c.floor && !stopHasWork(c.plan[0])) {
    freeStop(c.plan[0]);
    removePlan(ci, 0);
  }
  c.curStop = false;
  setPhase(c, IDLE, now, INF);
  if (settings.parking && !c.nplan) { c.parkCheck = true; c.parkCheckAt = now + settings.idle_delay; }
  else c.parkCheck = false;
}

void Twin::sanitize(int ci) {   // allocator._sanitize
  TCar& c = cars[ci];
  static bool seen[TW_MAX_PAX];
  for (int i = 0; i < TW_MAX_PAX; i++) seen[i] = pax_[i].state == P_RIDING && pax_[i].car == ci;
  int list[TW_MAX_PAX];
  for (int k = 0; k < c.nplan; k++) {
    int n = collect(c.plan[k], true, list);
    for (int j = 0; j < n; j++) seen[list[j]] = true;
    n = collect(c.plan[k], false, list);
    for (int j = 0; j < n; j++) {
      if (seen[list[j]]) seen[list[j]] = false;
      else pax_[list[j]].drop = -1;
    }
  }
  int rest[TW_MAX_PAX], nr = 0;
  for (int i = 0; i < TW_MAX_PAX; i++) if (seen[i]) rest[nr++] = i;
  for (int a = 1; a < nr; a++)
    for (int b = a; b > 0 && pax_[rest[b]].pid < pax_[rest[b - 1]].pid; b--) {
      int t = rest[b]; rest[b] = rest[b - 1]; rest[b - 1] = t;
    }
  for (int j = 0; j < nr; j++) {
    TPax& p = pax_[rest[j]];
    if (c.nplan && stopFloor_[c.plan[c.nplan - 1]] == p.dst) {
      p.drop = c.plan[c.nplan - 1];
    } else if (c.nplan < MAX_PLAN) {
      int s = newStop(p.dst);
      if (s < 0) continue;
      c.plan[c.nplan++] = s;
      p.drop = s;
    }
  }
}

bool Twin::reconcile(int ci, int floor, const int* q, int nq) {   // allocator.reconcile
  TCar& c = cars[ci];
  bool atStopBefore = c.hasLast && c.lastFloor == floor && !c.lastQ0None && c.lastQ0 == floor;
  bool changed = reorder(ci, q, nq);
  bool door = c.phase == DOOR_OPENING || c.phase == DWELL || c.phase == DOOR_CLOSING;
  if (nq && q[0] != floor && atStopBefore) {                       // departure
    if (door && c.floor == floor) {
      finishStop(ci);
      if (c.nplan) startMotion(ci, stopFloor_[c.plan[0]]);
      changed = true;
    } else if (c.phase == MOVING && c.moving && c.prof.x0 == (double)floor && c.prof.v0 == 0.0 &&
               c.profStart != now) {
      c.profStart = now;
      c.phaseStart = now;
      c.phaseEnd = now + c.prof.duration;
      changed = true;
    } else if (c.phase == IDLE && c.nplan) {
      c.floor = floor;
      startMotion(ci, stopFloor_[c.plan[0]]);
      changed = true;
    }
  } else if (!nq && atStopBefore) {                                // idle
    if (door && c.floor == floor) {
      finishStop(ci);
      changed = true;
    }
    if (c.phase == IDLE && settings.parking && !c.nplan && c.parkCheck &&
        c.parkCheckAt != now + settings.idle_delay) {
      c.parkCheckAt = now + settings.idle_delay;
      changed = true;
    }
  } else if (nq && q[0] == floor) {                                // arrival?
    bool heading = c.phase == MOVING && c.moving && c.prof.target == (double)floor;
    bool there = c.phase != MOVING && c.floor == floor;
    if (!heading && !there) {
      c.moving = false;
      c.floor = floor;
      setPhase(c, IDLE, now, INF);
      openDoors(ci);
      changed = true;
    } else if (there && c.phase == IDLE) {
      openDoors(ci);
      changed = true;
    }
  }
  if (c.phase == MOVING && c.nplan && c.moving && c.prof.target != (double)stopFloor_[c.plan[0]]) {
    startMotion(ci, stopFloor_[c.plan[0]]);
    changed = true;
  }
  if (changed) sanitize(ci);
  return changed;
}

void Twin::onState(int ci, double t, int floor, const int* queue, int nq) {   // TwinAllocator.on_state
  advanceTo(t);
  if (reconcile(ci, floor, queue, nq)) corrections++;
  TCar& c = cars[ci];
  c.hasLast = true;
  c.lastFloor = floor;
  c.lastQ0None = nq == 0;
  c.lastQ0 = nq ? queue[0] : 0;
}

}  // namespace sed
