// See twin.h. Every function mirrors its Python counterpart (named in comments);
// keep the arithmetic order identical so both twins stay bit-for-bit equal.
#include "twin.h"

#include <math.h>

namespace sed {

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
  nlive_ = 0;
  for (int i = 0; i < MAX_PAX; i++) order_[i] = (uint8_t)i;
  for (int s = 0; s < MAX_STOPS; s++) stopNext_[s] = (int16_t)(s + 1 < MAX_STOPS ? s + 1 : -1);
  freeFirst_ = 0;
  freeStops_ = MAX_STOPS;
  boardSeq_ = 0;
  rr_ = 0;
  repark_ = -1;
  autoPark_ = true;
  parkingVotes_ = 1;
  expected_ = received_ = 0;
  now = 0;
  corrections = 0;
}

void Twin::finishConfig() {
  for (int i = 0; i < ncars; i++) {
    Params& p = params[i];
    TCar& c = cars[i];
    p.vmax = c.vmax; p.accel = c.accel;
    p.t_open = c.t_open; p.t_close = c.t_close; p.t_board = c.board_mean; p.t_alight = c.board_mean;
    p.min_dwell = 0.0;
    p.w_wait = settings.w_wait; p.w_ride = settings.w_ride; p.fair_threshold = settings.fair_threshold;
    p.fair_weight = settings.fair_weight; p.monotone = settings.monotone;
    c.first = -1; c.nplan = 0; c.hasPark = false; c.moving = false; c.parkCheck = false;
    c.contact = Contact();
    setPhase(c, IDLE, 0.0, NEVER);
  }
  buildLegs();
  traffic_.reset(settings.window, floors[0]);
  parking_.configure(params, ncars, floors, nfloors, lobby, settings.lobby_prior, settings.uniform_prior,
                     settings.unavailable_prob, settings.busy_weight, settings.min_gain);
  configured = true;
}

void Twin::buildLegs() {   // cars of equal speed and acceleration share one table
  const int span = floors[nfloors - 1] - floors[0] + 1;
  int used = 0;
  for (int i = 0; i < ncars; i++) {
    Params& p = params[i];
    p.nlegs = 0;
    for (int j = 0; j < i && !p.nlegs; j++) {
      const Params& q = params[j];
      if (q.vmax == p.vmax && q.accel == p.accel) { p.leg_s = q.leg_s; p.leg_ms = q.leg_ms; p.nlegs = q.nlegs; }
    }
    if (p.nlegs || used + span > LEG_POOL) continue;
    for (int d = 0; d < span; d++) {
      legS_[used + d] = rest_to_rest_time(d, p.vmax, p.accel);
      legMs_[used + d] = rounded(1000.0 * legS_[used + d]);
    }
    p.leg_s = legS_ + used; p.leg_ms = legMs_ + used; p.nlegs = span;
    used += span;
  }
}

// ----------------------------------------------------------------------- stops / pax
int Twin::stopAt(const TCar& c, int pos) const {
  int s = c.first;
  while (pos-- > 0) s = stopNext_[s];
  return s;
}

int Twin::insertStop(int ci, int pos, int floor) {   // the caller has checked freeStops_
  TCar& c = cars[ci];
  int s = freeFirst_;
  freeFirst_ = stopNext_[s];
  freeStops_--;
  stopFloor_[s] = floor;
  if (pos == 0) {
    stopNext_[s] = c.first;
    c.first = (int16_t)s;
  } else {
    int prev = stopAt(c, pos - 1);
    stopNext_[s] = stopNext_[prev];
    stopNext_[prev] = (int16_t)s;
  }
  c.nplan++;
  return s;
}

void Twin::removeAfter(TCar& c, int prev) {   // nobody uses the stop any more
  int s = prev < 0 ? c.first : stopNext_[prev];
  if (prev < 0) c.first = stopNext_[s];
  else stopNext_[prev] = stopNext_[s];
  c.nplan--;
  stopNext_[s] = (int16_t)freeFirst_;
  freeFirst_ = s;
  freeStops_++;
}

void Twin::clearPlan(int ci) {
  for (int k = 0; k < nlive_; k++) {   // nobody may point to a slot that is used again
    Trip& t = trip_[order_[k]];
    if (t.car == ci) t.pick = t.drop = -1;
  }
  while (cars[ci].nplan) removeAfter(cars[ci], -1);
}

bool Twin::stopHasWork(int stop) const {
  for (int k = 0; k < nlive_; k++) {
    const Trip& t = trip_[order_[k]];
    if (t.pick == stop || t.drop == stop) return true;
  }
  return false;
}

int Twin::registerPax(double t, int src, int dst) {   // Simulation.register
  int slot = order_[nlive_++];
  Pax& p = pax_[slot];
  p.treq = t; p.tboard = -1.0; p.src = src; p.dst = dst;
  trip_[slot] = Trip();
  traffic_.record(t, src);
  return slot;
}

void Twin::release(int k) {
  uint8_t slot = order_[k];
  nlive_--;
  for (; k < nlive_; k++) order_[k] = order_[k + 1];
  order_[nlive_] = slot;
}

void Twin::boardNow(int slot, int ci) {
  Trip& t = trip_[slot];
  t.riding = true;
  t.car = (int8_t)ci;
  t.pick = -1;
  t.boardSeq = ++boardSeq_;
  pax_[slot].tboard = now;
}

// ------------------------------------------------------------------------ elevator
void Twin::position(const TCar& c, double t, double* x, double* v) const {   // Elevator.position
  if (c.phase == MOVING && c.moving) { c.prof.stateAt(t - c.profStart, x, v); return; }
  *x = (double)c.floor; *v = 0.0;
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
  setPhase(c, DOOR_OPENING, now, now + c.t_open);
}

void Twin::departOrOpen(int ci) {
  TCar& c = cars[ci];
  if (firstFloor(c) == c.floor) openDoors(ci);
  else startMotion(ci, firstFloor(c));
}

void Twin::park(int ci, int floor) {   // Elevator.park
  TCar& c = cars[ci];
  if (c.nplan) return;
  c.parkCheck = false;
  c.hasPark = true;
  c.parkTarget = floor;
  startMotion(ci, floor);
}

void Twin::dropFromPlan(int ci, int slot) {   // Elevator._drop_from_plan
  TCar& c = cars[ci];
  trip_[slot].pick = trip_[slot].drop = -1;
  int prev = c.first;
  while (stopNext_[prev] >= 0) {
    if (stopHasWork(stopNext_[prev])) prev = stopNext_[prev];
    else removeAfter(c, prev);
  }
}

double Twin::exchange(int ci, int stop) {   // Elevator._exchange (twin: mean times, no weight limit)
  TCar& c = cars[ci];
  double busy = 0.0;
  int riding = 0;
  for (int k = 0; k < nlive_;) {
    const Trip& t = trip_[order_[k]];
    if (t.riding && t.drop == stop) {
      busy += c.board_mean;
      release(k);
      continue;
    }
    riding += t.riding && t.car == ci;
    k++;
  }
  for (int k = 0; k < nlive_;) {
    int slot = order_[k];
    if (trip_[slot].pick != stop) { k++; continue; }
    if (riding >= c.capacity) {   // left behind: calls again
      dropFromPlan(ci, slot);
      release(k);
      continue;
    }
    boardNow(slot, ci);
    busy += c.board_mean;
    riding++;
    k++;
  }
  return busy;
}

void Twin::onPlanChanged(int ci) {   // Elevator._on_plan_changed
  TCar& c = cars[ci];
  if (c.phase == IDLE) {
    if (c.nplan) departOrOpen(ci);
  } else if (c.phase == MOVING) {
    bool has = c.nplan > 0 || c.hasPark;
    int target = c.nplan ? firstFloor(c) : c.parkTarget;
    if (has && (!c.moving || (double)target != c.prof.target)) startMotion(ci, target);
  } else if (c.phase == DWELL) {
    if (stopHasWork(c.first)) c.phaseEnd += exchange(ci, c.first);
  } else if (c.phase == DOOR_CLOSING) {
    if (stopHasWork(c.first)) {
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
    if (autoPark_) tryPark(ci);
  } else if (c.phase == MOVING) {
    finishMotion(ci);
    if (c.nplan && firstFloor(c) == c.floor) {
      openDoors(ci);
    } else {
      c.hasPark = false;
      setPhase(c, IDLE, now, NEVER);
    }
  } else if (c.phase == DOOR_OPENING) {
    double dwell = exchange(ci, c.first);
    setPhase(c, DWELL, now, now + dwell);
  } else if (c.phase == DWELL) {
    setPhase(c, DOOR_CLOSING, now, now + c.t_close);
  } else if (c.phase == DOOR_CLOSING) {
    removeAfter(c, -1);
    if (c.nplan) {
      departOrOpen(ci);
    } else {
      setPhase(c, IDLE, now, NEVER);
      if (settings.parking) { c.parkCheck = true; c.parkCheckAt = now + settings.idle_delay; }
    }
  }
}

// ---------------------------------------------------------------------- simulation
double Twin::eventTime(const TCar& c) {   // Elevator.next_event_time
  return c.phase == IDLE ? (c.parkCheck ? c.parkCheckAt : NEVER) : c.phaseEnd;
}

bool Twin::step(double until) {   // Simulation.step (car events only), if the next one is due by `until`
  int best = 0;
  for (int i = 1; i < ncars; i++)
    if (eventTime(cars[i]) < eventTime(cars[best])) best = i;
  double t = eventTime(cars[best]);
  if (t >= NEVER || t > until) return false;
  if (t > now) now = t;
  const TCar& c = cars[best];
  int before = c.phase;
  onEvent(best);
  // a real car reports arrivals, departures and becoming idle (parking moves are only predictions)
  if (c.phase != before && (c.phase == DOOR_OPENING || c.phase == MOVING || c.phase == IDLE) &&
      (c.nplan || before == DOOR_CLOSING))
    expectReport(best);
  return true;
}

void Twin::advanceTo(double t) {
  while (step(t)) {}
  if (t > now) now = t;
}

// ------------------------------------------------------------------------ planning
void Twin::buildWorld() {   // Simulation.view() -> planner World
  World& w = world_;
  static int16_t place[MAX_STOPS];   // stop slot -> index in World::stops
  w.now = now; w.ncars = ncars; w.pax = pax_;
  int nstops = 0;
  for (int ci = 0; ci < ncars; ci++) {
    const TCar& c = cars[ci];
    Car& k = w.cars[ci];
    k.phase = c.phase; k.floor = c.floor;
    position(c, now, &k.x, &k.v);
    k.phase_start = c.phaseStart; k.phase_end = c.phaseEnd;
    k.st_off = (uint16_t)nstops; k.nst = (uint16_t)c.nplan;
    k.non = 0;
    for (int s = c.first; s >= 0; s = stopNext_[s]) {
      place[s] = (int16_t)nstops;
      Stop& st = w.stops[nstops++];
      st.floor = stopFloor_[s];
      st.npk = st.ndr = 0;
    }
  }
  for (int k = 0; k < nlive_; k++) {
    const Trip& t = trip_[order_[k]];
    if (t.pick >= 0) w.stops[place[t.pick]].npk++;
    if (t.drop >= 0) w.stops[place[t.drop]].ndr++;
    if (t.riding) w.cars[t.car].non++;
  }
  int nrefs = 0;
  for (int i = 0; i < nstops; i++) {
    Stop& st = w.stops[i];
    st.pk_off = (uint16_t)nrefs; nrefs += st.npk; st.npk = 0;
    st.dr_off = (uint16_t)nrefs; nrefs += st.ndr; st.ndr = 0;
  }
  for (int ci = 0; ci < ncars; ci++) {
    Car& k = w.cars[ci];
    k.on_off = (uint16_t)nrefs; nrefs += k.non; k.non = 0;
  }
  for (int k = 0; k < nlive_; k++) {
    uint8_t slot = order_[k];
    const Trip& t = trip_[slot];
    if (t.pick >= 0) { Stop& st = w.stops[place[t.pick]]; w.refs[st.pk_off + st.npk++] = slot; }
    if (t.drop >= 0) { Stop& st = w.stops[place[t.drop]]; w.refs[st.dr_off + st.ndr++] = slot; }
    if (t.riding) {   // in boarding order
      Car& c = w.cars[t.car];
      int at = c.non++;
      uint8_t* on = w.refs + c.on_off;
      for (; at > 0 && trip_[on[at - 1]].boardSeq > t.boardSeq; at--) on[at] = on[at - 1];
      on[at] = slot;
    }
  }
}

double Twin::lookAheadWeight() {   // Simulation.look_ahead_weight
  return settings.w_route_end + settings.w_route_end_load * traffic_.callsPerMin(now) / ncars;
}

void Twin::admit(int slot, const Result& r) {   // Simulation.admit: the car inserts the passenger into its plan
  Trip& t = trip_[slot];
  TCar& c = cars[r.car];
  t.car = (int8_t)r.car;
  t.pick = (int16_t)(r.pmerge ? stopAt(c, r.pidx) : insertStop(r.car, r.pidx, pax_[slot].src));
  t.drop = (int16_t)(r.dmerge ? stopAt(c, r.didx) : insertStop(r.car, r.didx, pax_[slot].dst));
  c.hasPark = false;
  c.parkCheck = false;
  onPlanChanged(r.car);
}

// Cars (bit mask) that may get the call: they serve it and are not silent, unless all that serve it are.
uint32_t Twin::candidates(int src, int dst) {   // TwinAllocator._candidates
  uint32_t eligible = 0;
  for (int i = 0; i < ncars; i++)
    if (params[i].serves(src) && params[i].serves(dst)) eligible |= 1u << i;
  if (!eligible) return 0;
  uint32_t heard = eligible & ~silent();
  return heard ? heard : eligible;
}

int Twin::firstToFinish(uint32_t mask) {   // TwinAllocator._first_to_finish
  findFree();
  int best = -1;
  for (int i = 0; i < ncars; i++)
    if ((mask >> i & 1u) && (best < 0 || free_[i].seconds < free_[best].seconds)) best = i;
  return best;
}

int Twin::onRequest(double t, int src, int dst, CarScore* trace) {   // TwinAllocator.on_request
  afterReply();
  advanceTo(t);
  uint32_t mask = candidates(src, dst);
  if (!mask) return -1;
  int only = -1;
  if (settings.round_robin) {
    int n = 0;
    for (int i = 0; i < ncars; i++) n += mask >> i & 1u;
    int nth = rr_++ % n;
    for (only = 0; !(mask >> only & 1u) || nth-- > 0;) only++;
  }
  int car;
  if (nlive_ >= MAX_PAX || freeStops_ < 2) {   // full: answer without following the passenger
    car = only >= 0 ? only : firstToFinish(mask);
    traffic_.record(t, src);
    for (int i = 0; trace && i < ncars; i++) trace[i] = CarScore();
  } else {
    int slot = registerPax(t, src, dst);
    double mu = lookAheadWeight();
    buildWorld();
    Result r = dispatch(world_, params, slot, settings.mode, mu, ~mask, only, trace);
    if (r.ok && settings.mode != MODE_MARGINAL)   // the car controller orders the stops by the marginal cost
      r = dispatch(world_, params, slot, MODE_MARGINAL, mu, 0, r.car);
    if (r.ok) {
      car = r.car;
      admit(slot, r);
      repark_ = car;
    } else {   // only with monotone_ride, after contradictory reports
      release(nlive_ - 1);
      car = firstToFinish(mask);
    }
  }
  chosen(car);
  return car;
}

// -------------------------------------------------------------------------- parking
void Twin::findFree() {   // Simulation.next_free of every car
  buildWorld();
  for (int i = 0; i < ncars; i++) {
    const TCar& c = cars[i];
    if (c.nplan) {
      const Car& k = world_.cars[i];
      free_[i] = {world_.stops[k.st_off + k.nst - 1].floor, plan_end_time(world_, i, params[i]) - now};
    } else {
      free_[i] = {c.hasPark ? c.parkTarget : c.floor, 0.0};
    }
  }
}

bool Twin::parkBetter(int ci) {   // with free_ up to date
  int floor;
  if (!parking_.choose(ci, free_, traffic_, now, &floor)) return false;
  park(ci, floor);
  if (!cars[ci].nplan) free_[ci].floor = floor;
  return true;
}

bool Twin::tryPark(int ci) {   // Simulation.try_park
  findFree();
  return parkBetter(ci);
}

void Twin::afterReply() {   // Simulation.repark_others
  const int busy = repark_;
  repark_ = -1;
  if (busy < 0 || !autoPark_ || !settings.parking) return;
  bool known = false;
  int left = MAX_REPARK;
  for (int i = 0; i < ncars && left; i++) {
    if (i == busy || cars[i].nplan || cars[i].parkCheck) continue;
    if (!known) findFree();
    known = true;
    parkBetter(i);
    left--;
  }
}

}  // namespace sed
