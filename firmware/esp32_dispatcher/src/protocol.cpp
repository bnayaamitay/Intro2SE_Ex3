#include "protocol.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace sed {

namespace {

struct Reader {
  const char* p;
  bool ok = true;
  explicit Reader(const char* s) : p(s) {}
  void skip() { while (*p == ' ' || *p == '\t' || *p == '\r') p++; }
  double num() {
    skip();
    char* end;
    double v = strtod(p, &end);
    if (end == p) ok = false;
    p = end;
    return v;
  }
  long integer() {
    skip();
    char* end;
    long v = strtol(p, &end, 10);
    if (end == p) ok = false;
    p = end;
    return v;
  }
  bool word(const char* w) {
    skip();
    size_t n = strlen(w);
    if (strncmp(p, w, n) == 0 && (p[n] == ' ' || p[n] == 0 || p[n] == '\r')) {
      p += n;
      return true;
    }
    return false;
  }
  bool atEnd() { skip(); return *p == 0 || *p == '\n'; }
};

int findPax(const World& w, long pid) {
  for (int i = 0; i < w.npax; i++)
    if (w.pax[i].pid == pid) return i;
  return -1;
}

const char* NAME = "SmartElevatorESP32";
const char* VERSION = "1.0.0";

}  // namespace

bool ProtocolHandler::parseRequest(const char* line, int* seq, int* newIdx, int* onlyCar,
                                   const char** err) {
  Reader r(line);
  r.word("REQ");
  World& w = world_;
  *seq = (int)r.integer();
  w.now = r.num();
  long newPid = r.integer();
  *onlyCar = (int)r.integer();
  w.npax = (int)r.integer();
  if (!r.ok || w.npax < 1 || w.npax > MAX_PAX) { *err = "bad pax count"; return false; }
  for (int i = 0; i < w.npax; i++) {
    Pax& x = w.pax[i];
    x.pid = (int32_t)r.integer();
    x.treq = r.num();
    x.src = (int)r.integer();
    x.dst = (int)r.integer();
    x.tboard = r.num();
    x.dir = x.dst > x.src ? 1 : -1;
  }
  *newIdx = findPax(w, newPid);
  if (*newIdx < 0) { *err = "new pid not in table"; return false; }
  w.ncars = (int)r.integer();
  if (!r.ok || w.ncars < 1 || w.ncars > MAX_CARS) { *err = "bad car count"; return false; }
  w.nstops = 0;
  w.nrefs = 0;
  auto readRefs = [&](uint16_t* off, uint16_t* cnt) -> bool {
    long n = r.integer();
    if (!r.ok || n < 0 || w.nrefs + n > MAX_REFS) return false;
    *off = (uint16_t)w.nrefs;
    *cnt = (uint16_t)n;
    for (long i = 0; i < n; i++) {
      int idx = findPax(w, r.integer());
      if (idx < 0) return false;
      w.refs[w.nrefs++] = (uint16_t)idx;
    }
    return r.ok;
  };
  for (int c = 0; c < w.ncars; c++) {
    Car& car = w.cars[c];
    car.id = (int)r.integer();
    car.phase = (int)r.integer();
    car.floor = (int)r.integer();
    car.x = r.num();
    car.v = r.num();
    car.phase_start = r.num();
    car.phase_end = r.num();
    if (!readRefs(&car.on_off, &car.non)) { *err = "bad onboard list"; return false; }
    long ns = r.integer();
    if (!r.ok || ns < 0 || ns + 2 > MAX_PLAN || w.nstops + ns > MAX_STOPS_TOTAL) {
      *err = "bad stop count";
      return false;
    }
    car.st_off = (uint16_t)w.nstops;
    car.nst = (uint16_t)ns;
    for (long s = 0; s < ns; s++) {
      Stop& st = w.stops[w.nstops++];
      st.floor = (int)r.integer();
      if (!readRefs(&st.pk_off, &st.npk) || !readRefs(&st.dr_off, &st.ndr)) {
        *err = "bad stop lists";
        return false;
      }
    }
  }
  if (!r.ok || !r.atEnd()) { *err = "trailing or malformed tokens"; return false; }
  return true;
}

void ProtocolHandler::handle(const char* line, char* out, size_t n, uint32_t (*micros_now)()) {
  Reader r(line);
  if (r.word("PING")) {
    snprintf(out, n, "PONG %s %s", NAME, VERSION);
    return;
  }
  if (r.word("STATS")) {
    snprintf(out, n, "STATS %lu %lu %.1f %lu", (unsigned long)requests_, (unsigned long)errors_,
             requests_ ? (double)total_us_ / requests_ : 0.0, (unsigned long)max_us_);
    return;
  }
  if (r.word("CFG")) {
    Params p;
    p.floor_height = r.num(); p.vmax = r.num(); p.accel = r.num();
    p.t_open = r.num(); p.t_close = r.num(); p.t_board = r.num(); p.t_alight = r.num();
    p.min_dwell = r.num(); p.capacity = (int)r.integer();
    p.w_wait = r.num(); p.w_ride = r.num(); p.fair_threshold = r.num(); p.fair_weight = r.num();
    p.w_route_end = r.num(); p.monotone = r.integer() != 0; p.mode = (int)r.integer();
    if (!r.ok || !r.atEnd() || p.vmax <= 0 || p.accel <= 0 || p.capacity < 1 || p.mode < 0 || p.mode > 2) {
      errors_++;
      snprintf(out, n, "ERR - bad CFG");
      return;
    }
    params_ = p;
    snprintf(out, n, "OK CFG");
    return;
  }
  if (r.word("REQ")) {
    uint32_t t0 = micros_now ? micros_now() : 0;
    int seq = -1, idx = -1, onlyCar = -1;
    const char* err = "parse error";
    if (!parseRequest(line, &seq, &idx, &onlyCar, &err)) {
      errors_++;
      snprintf(out, n, "ERR %d %s", seq, err);
      return;
    }
    Result res = dispatch(world_, params_, idx, onlyCar);
    uint32_t dt = micros_now ? micros_now() - t0 : 0;
    if (!res.ok) {
      errors_++;
      snprintf(out, n, "ERR %d no feasible car", seq);
      return;
    }
    requests_++;
    total_us_ += dt;
    if (dt > max_us_) max_us_ = dt;
    snprintf(out, n, "ASSIGN %d %d %d %d %d %d %.17g %.17g %.17g %.17g %lu %lu", seq, res.car,
             res.pidx, res.pmerge ? 1 : 0, res.didx, res.dmerge ? 1 : 0, res.score, res.marginal,
             res.board, res.arrival, (unsigned long)res.evaluations, (unsigned long)dt);
    return;
  }
  errors_++;
  snprintf(out, n, "ERR - unknown command");
}

}  // namespace sed
