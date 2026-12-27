#include "protocol.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

namespace sed {

namespace {

const char* NAME = "SmartElevatorESP32";
const char* VERSION = "2.1.0";   // 2.1.0: allocation algorithm v2, five new settings keys

bool startsWith(const char* s, const char* w) {
  size_t n = strlen(w);
  return strncmp(s, w, n) == 0 && (s[n] == ' ' || s[n] == 0 || s[n] == '\r');
}

bool num(const Json& j, int obj, const char* key, double* out, double minimum, bool exclusive) {
  int n = j.get(obj, key);
  if (n < 0 || j.node(n).type != JNode::NUM) return false;
  double v = j.node(n).num;
  if (!isfinite(v) || (exclusive ? v <= minimum : v < minimum)) return false;
  *out = v;
  return true;
}

bool integer(const Json& j, int obj, const char* key, int* out) {
  int n = j.get(obj, key);
  if (!j.isInt(n)) return false;
  *out = (int)j.node(n).num;
  return true;
}

// Python's `a // b` for positive floats (floor(a / b) can be one too high after rounding).
double floorDiv(double a, double b) {
  double q = (a - fmod(a, b)) / b;
  double whole = floor(q);
  return q - whole > 0.5 ? whole + 1.0 : whole;
}

// People that physically fit: limited by max_persons and by the average weight (SimulationConfig.capacity).
int capacityOf(int persons, double max_weight, double mean) {
  double by_weight = floorDiv(max_weight, mean);
  return by_weight >= persons ? persons : by_weight < 1 ? 1 : (int)by_weight;
}

// People to plan for: they stay below max weight with about 98 % probability (SimulationConfig.safe_capacity).
int safeCapacityOf(int persons, double max_weight, double mean) {
  int n = capacityOf(persons, max_weight, mean);
  if (n < persons) n++;   // more are certainly too heavy
  while (n > 1 && n * mean + 0.32 * mean * sqrt((double)n) > max_weight) n--;
  return n;
}

}  // namespace

namespace {

uint64_t hashOf(const char* s, int len) {   // FNV-1a
  uint64_t h = 1469598103934665603ULL;
  for (int i = 0; i < len; i++) h = (h ^ (uint8_t)s[i]) * 1099511628211ULL;
  return h;
}

}  // namespace

bool ProtocolHandler::looksLikeState(const char* line) {
  return (strstr(line, "\"elevator_id\"") || strstr(line, "\"queue\"")) && !strstr(line, "\"request_id\"") &&
         !strstr(line, "\"building\"");
}

bool ProtocolHandler::isState(int root) const {
  return (json_.get(root, "elevator_id") >= 0 || json_.get(root, "queue") >= 0) &&
         json_.get(root, "request_id") < 0;
}

void ProtocolHandler::refuse(int root, const char* reason, char* out, size_t n) const {
  int rid = json_.get(root, "request_id");
  if (rid >= 0 && json_.node(rid).type == JNode::STR && json_.node(rid).len > 0)
    snprintf(out, n, "ERR %s request_id=%.*s", reason, json_.node(rid).len, json_.node(rid).str);
  else
    snprintf(out, n, "ERR %s", reason);
}

bool ProtocolHandler::tooLong(const char* head, char* out, size_t n) {
  errors_++;
  if (looksLikeState(head)) return false;
  snprintf(out, n, "ERR line-too-long");
  return true;
}

int ProtocolHandler::recall(uint64_t key) const {
  for (int i = 0; i < nseen_; i++)
    if (seen_key_[i] == key) return seen_car_[i];
  return -1;
}

void ProtocolHandler::remember(uint64_t key, int car) {
  seen_key_[seen_next_] = key;
  seen_car_[seen_next_] = (uint8_t)car;
  seen_next_ = (seen_next_ + 1) % MAX_REMEMBERED;
  if (nseen_ < MAX_REMEMBERED) nseen_++;
}

int ProtocolHandler::carIndex(const JNode& id) const {
  if (id.type != JNode::STR) return -1;
  for (int i = 0; i < twin_.ncars; i++)
    if ((int)strlen(twin_.cars[i].id) == id.len && strncmp(twin_.cars[i].id, id.str, id.len) == 0) return i;
  return -1;
}

bool ProtocolHandler::parseFloors(int node, int* out, int* n, const char** err) {
  const JNode& f = json_.node(node);
  *n = 0;
  if (f.type == JNode::OBJ) {
    static const char* const keys[] = {"min", "max", nullptr};
    int lo, hi;
    if (!json_.onlyKeys(node, keys) || !integer(json_, node, "min", &lo) || !integer(json_, node, "max", &hi) ||
        hi < lo) {
      *err = "bad floors range";
      return false;
    }
    if ((double)hi - lo >= MAX_FLOORS) { *err = "too many floors"; return false; }
    for (int x = lo; x <= hi; x++) out[(*n)++] = x;
    return true;
  }
  if (f.type == JNode::ARR && f.count > 0) {
    if (f.count > MAX_FLOORS) { *err = "too many floors"; return false; }
    for (int c = f.child; c >= 0; c = json_.node(c).next) {
      if (!json_.isInt(c)) { *err = "floor must be an integer"; return false; }
      int v = (int)json_.node(c).num, k = *n;
      while (k > 0 && out[k - 1] > v) { out[k] = out[k - 1]; k--; }   // keep sorted
      if (k > 0 && out[k - 1] == v) { *err = "duplicate floor"; return false; }
      out[k] = v;
      (*n)++;
    }
    if ((double)out[*n - 1] - out[0] >= MAX_FLOORS) { *err = "too many floors"; return false; }
    return true;
  }
  *err = "floors must be {min,max} or a non-empty array";
  return false;
}

bool ProtocolHandler::settings(int root, const char** err) {
  static const char* const keys[] = {"algorithm", "wait_weight", "ride_weight", "fairness_threshold_s",
                                     "fairness_weight", "route_end_weight", "route_end_load_weight",
                                     "monotone_ride", "parking", "idle_delay_s", "demand_window_s",
                                     "lobby_prior_weight", "uniform_prior_weight", "unavailable_prob",
                                     "busy_weight", "min_gain_s", "mean_weight_kg", nullptr};
  if (!json_.onlyKeys(root, keys)) { *err = "unknown settings key"; return false; }
  Settings s = pending_;
  int a = json_.get(root, "algorithm");
  if (a >= 0) {
    s.round_robin = false;
    if (json_.strEq(a, "mci")) s.mode = MODE_MARGINAL;
    else if (json_.strEq(a, "greedy")) s.mode = MODE_SELFISH;
    else if (json_.strEq(a, "nearest")) s.mode = MODE_WAIT_ONLY;
    else if (json_.strEq(a, "round_robin")) { s.mode = MODE_MARGINAL; s.round_robin = true; }
    else { *err = "unknown algorithm"; return false; }
  }
  struct { const char* k; double* v; double lo; bool ex; } nums[] = {
      {"wait_weight", &s.w_wait, 0, false},          {"ride_weight", &s.w_ride, 0, false},
      {"fairness_threshold_s", &s.fair_threshold, 0, false}, {"fairness_weight", &s.fair_weight, 0, false},
      {"route_end_weight", &s.w_route_end, 0, false},
      {"route_end_load_weight", &s.w_route_end_load, 0, false}, {"idle_delay_s", &s.idle_delay, 0, false},
      {"uniform_prior_weight", &s.uniform_prior, 0, false}, {"unavailable_prob", &s.unavailable_prob, 0, false},
      {"busy_weight", &s.busy_weight, 0, false},     {"min_gain_s", &s.min_gain, 0, false},
      {"demand_window_s", &s.window, 0, true},        {"lobby_prior_weight", &s.lobby_prior, 0, false},
      {"mean_weight_kg", &s.mean_weight, 0, true}};
  for (auto& e : nums)
    if (json_.get(root, e.k) >= 0 && !num(json_, root, e.k, e.v, e.lo, e.ex)) { *err = e.k; return false; }
  if (s.unavailable_prob >= 1) { *err = "unavailable_prob"; return false; }
  struct { const char* k; bool* v; } bools[] = {{"monotone_ride", &s.monotone}, {"parking", &s.parking}};
  for (auto& e : bools) {
    int n = json_.get(root, e.k);
    if (n < 0) continue;
    if (json_.node(n).type != JNode::BOOL) { *err = e.k; return false; }
    *e.v = json_.node(n).boolean;
  }
  pending_ = s;
  return true;
}

bool ProtocolHandler::configure(int root, const char** err) {
  static const char* const rootKeys[] = {"seed", "building", nullptr};
  static const char* const bKeys[] = {"name", "address", "floors", "metadata", "elevators", nullptr};
  static const char* const eKeys[] = {"id", "floors", "initial_floor", "max_weight_kg", "max_persons",
                                      "door_open_s", "door_close_s", "max_speed_floors_per_s",
                                      "acceleration_floors_per_s2", "boarding_time_s", nullptr};
  static const char* const btKeys[] = {"mean", "std", "min", nullptr};
  int seed;
  if (!json_.onlyKeys(root, rootKeys) || !integer(json_, root, "seed", &seed)) { *err = "config: seed"; return false; }
  int b = json_.get(root, "building");
  if (b < 0 || !json_.onlyKeys(b, bKeys) || json_.node(json_.get(b, "name")).type != JNode::STR) {
    *err = "config: building";
    return false;
  }
  Twin& t = twin_;
  t.reset();
  nseen_ = seen_next_ = 0;
  t.configured = false;
  t.settings = pending_;
  int fn = json_.get(b, "floors");
  if (fn < 0 || !parseFloors(fn, t.floors, &t.nfloors, err)) return false;
  t.lobby = t.floors[0];
  for (int k = 0; k < t.nfloors; k++) if (t.floors[k] == 0) t.lobby = 0;
  int meta = json_.get(b, "metadata");
  if (meta >= 0 && json_.get(meta, "lobby_floor") >= 0 && !integer(json_, meta, "lobby_floor", &t.lobby)) {
    *err = "config: lobby_floor";
    return false;
  }
  int el = json_.get(b, "elevators");
  if (el < 0 || json_.node(el).type != JNode::ARR || json_.node(el).count < 1) { *err = "config: elevators"; return false; }
  if (json_.node(el).count > MAX_CARS) { *err = "config: too many elevators"; return false; }
  t.ncars = 0;
  for (int e = json_.node(el).child; e >= 0; e = json_.node(e).next) {
    int i = t.ncars;
    TCar& c = t.cars[i];
    Params& p = t.params[i];
    p = Params();
    int idn = json_.get(e, "id");
    if (!json_.onlyKeys(e, eKeys) || idn < 0 || json_.node(idn).type != JNode::STR || json_.node(idn).len < 1 ||
        json_.node(idn).len >= ID_LEN) {
      *err = "config: elevator id";
      return false;
    }
    if (carIndex(json_.node(idn)) >= 0) { *err = "config: duplicate elevator id"; return false; }
    memcpy(c.id, json_.node(idn).str, json_.node(idn).len);
    c.id[json_.node(idn).len] = 0;
    int ef[MAX_FLOORS], nef = 0;
    int efn = json_.get(e, "floors");
    if (efn < 0 || !parseFloors(efn, ef, &nef, err)) return false;
    p.floor_min = t.floors[0];
    for (int k = 0; k < nef; k++) {
      bool inB = false;
      for (int g = 0; g < t.nfloors; g++) inB |= t.floors[g] == ef[k];
      if (!inB) { *err = "config: elevator floor outside building"; return false; }
      p.serve(ef[k]);
    }
    int init, persons;
    double weight, bstd, bmin;
    int bt = json_.get(e, "boarding_time_s");
    if (!integer(json_, e, "initial_floor", &init) || !p.serves(init) ||
        !integer(json_, e, "max_persons", &persons) || persons < 1 ||
        !num(json_, e, "max_weight_kg", &weight, 0, true) || !num(json_, e, "door_open_s", &c.t_open, 0, false) ||
        !num(json_, e, "door_close_s", &c.t_close, 0, false) ||
        !num(json_, e, "max_speed_floors_per_s", &c.vmax, 0, true) ||
        !num(json_, e, "acceleration_floors_per_s2", &c.accel, 0, true) || bt < 0 ||
        !json_.onlyKeys(bt, btKeys) || !num(json_, bt, "mean", &c.board_mean, 0, true) ||
        !num(json_, bt, "std", &bstd, 0, false) || !num(json_, bt, "min", &bmin, 0, false) || bmin > c.board_mean) {
      *err = "config: elevator fields";
      return false;
    }
    c.capacity = capacityOf(persons, weight, t.settings.mean_weight);
    p.capacity = safeCapacityOf(persons, weight, t.settings.mean_weight);
    c.floor = init;
    t.ncars++;
  }
  t.finishConfig();
  return true;
}

void ProtocolHandler::writeScores(char* out, size_t n) const {
  const Settings& s = twin_.settings;
  const char* mode = s.round_robin ? "round_robin" : s.mode == MODE_SELFISH ? "greedy"
                     : s.mode == MODE_WAIT_ONLY ? "nearest" : "mci";
  size_t pos = (size_t)snprintf(out, n, "SCORES {\"request_id\":\"%s\",\"mode\":\"%s\",\"cars\":[", scored_id_, mode);
  for (int i = 0; i < twin_.ncars && pos < n; i++) {
    const CarScore& c = trace_[i];
    const char* sep = i ? "," : "";
    if (c.feasible)
      pos += (size_t)snprintf(out + pos, n - pos, "%s[\"%s\",%.6f,%.6f,%.6f,%.6f]", sep, twin_.cars[i].id, c.score,
                              c.marginal, c.board, c.arrival);
    else
      pos += (size_t)snprintf(out + pos, n - pos, "%s[\"%s\",null,null,null,null]", sep, twin_.cars[i].id);
  }
  if (pos + 3 > n) snprintf(out, n, "ERR scores too long");   // never send half a list
  else snprintf(out + pos, n - pos, "]}");
}

bool ProtocolHandler::handle(const char* line, char* out, size_t n, uint32_t (*micros_now)()) {
  while (*line == ' ' || *line == '\t') line++;
  if (startsWith(line, "PING")) {
    snprintf(out, n, "PONG %s %s", NAME, VERSION);
    return true;
  }
  if (startsWith(line, "STATS")) {
    snprintf(out, n, "STATS requests=%lu states=%lu corrections=%lu errors=%lu avg_us=%lu max_us=%lu"
             " park_avg_us=%lu park_max_us=%lu",
             (unsigned long)requests_, (unsigned long)states_, (unsigned long)twin_.corrections,
             (unsigned long)errors_, answer_.average(requests_), (unsigned long)answer_.max_us,
             park_.average(requests_), (unsigned long)park_.max_us);
    return true;
  }
  if (startsWith(line, "EXPLAIN 1") || startsWith(line, "EXPLAIN 0")) {
    explain_ = line[8] == '1';
    have_scores_ = false;
    snprintf(out, n, "OK EXPLAIN");
    return true;
  }
  if (startsWith(line, "SCORES")) {
    if (have_scores_) writeScores(out, n);
    else snprintf(out, n, "ERR no scores");
    return true;
  }
  const char* err = nullptr;
  if (startsWith(line, "SETTINGS")) {
    int root = json_.parse(line + 8);
    if (root < 0 || !settings(root, &err)) {
      errors_++;
      snprintf(out, n, "ERR %s", root < 0 ? json_.error() : err);
      return true;
    }
    explain_ = have_scores_ = false;   // a new session starts with explain off
    snprintf(out, n, "OK SETTINGS");
    return true;
  }
  int root = json_.parse(line);
  if (root < 0 || json_.node(root).type != JNode::OBJ) {
    errors_++;
    if (looksLikeState(line)) return false;
    snprintf(out, n, "ERR %s", root < 0 ? json_.error() : "expected a JSON object");
    return true;
  }
  if (isState(root)) {                      // never answered
    if (twin_.configured) elevatorState(root);
    else errors_++;
    return false;
  }
  if (json_.get(root, "building") >= 0) {   // SimulationConfig
    have_scores_ = false;
    if (!configure(root, &err)) {
      errors_++;
      twin_.configured = false;
      snprintf(out, n, "ERR %s", err);
      return true;
    }
    snprintf(out, n, "OK CONFIG");
    return true;
  }
  if (!twin_.configured) {
    errors_++;
    refuse(root, "not configured", out, n);
    return true;
  }
  if (json_.get(root, "dst") >= 0) return request(root, out, n, micros_now);
  errors_++;
  refuse(root, "unrecognised message", out, n);
  return true;
}

bool ProtocolHandler::request(int root, char* out, size_t n, uint32_t (*micros_now)()) {   // contract Request
  static const char* const keys[] = {"request_id", "time_s", "src", "dst", nullptr};
  int rid = json_.get(root, "request_id");
  double t;
  int src, dst;
  if (!json_.onlyKeys(root, keys) || rid < 0 || json_.node(rid).type != JNode::STR || json_.node(rid).len < 1 ||
      !num(json_, root, "time_s", &t, 0, false) || !integer(json_, root, "src", &src) ||
      !integer(json_, root, "dst", &dst) || src == dst) {
    errors_++;
    refuse(root, "bad Request", out, n);
    return true;
  }
  have_scores_ = false;
  CarScore* trace = explain_ ? trace_ : nullptr;
  const JNode& id = json_.node(rid);
  const uint64_t key = hashOf(id.str, id.len);
  uint32_t t0 = micros_now();
  int car = recall(key);
  if (car >= 0) {                       // asked again: same answer, no new passenger
    for (int i = 0; trace && i < twin_.ncars; i++) trace[i] = CarScore();
  } else {
    car = twin_.onRequest(t, src, dst, trace);
    if (car >= 0) remember(key, car);
  }
  uint32_t us = micros_now() - t0;
  if (car < 0) {
    errors_++;
    char reason[64];
    snprintf(reason, sizeof reason, "no elevator serves %d->%d", src, dst);
    refuse(root, reason, out, n);
    return true;
  }
  if (trace) {
    int len = id.len < (int)sizeof scored_id_ ? id.len : 0;
    memcpy(scored_id_, id.str, (size_t)len);
    scored_id_[len] = 0;
    have_scores_ = true;
  }
  requests_++;
  answer_.add(us);
  after_ = true;
  snprintf(out, n, "{\"request_id\":\"%.*s\",\"elevator_id\":\"%s\"}", id.len, id.str, twin_.cars[car].id);
  return true;
}

void ProtocolHandler::afterReply(uint32_t (*micros_now)()) {
  if (!after_) return;
  after_ = false;
  uint32_t t0 = micros_now();
  twin_.afterReply();
  park_.add(micros_now() - t0);
}

void ProtocolHandler::elevatorState(int root) {   // contract ElevatorState
  static const char* const keys[] = {"elevator_id", "time_s", "floor", "queue", "persons", "load_kg", nullptr};
  int idn = json_.get(root, "elevator_id"), qn = json_.get(root, "queue");
  int car = idn >= 0 ? carIndex(json_.node(idn)) : -1;
  double t;
  int floor_;
  int q[MAX_STOPS], nq = 0;
  bool ok = json_.onlyKeys(root, keys) && car >= 0 && num(json_, root, "time_s", &t, 0, false) &&
            integer(json_, root, "floor", &floor_) && json_.node(qn).type == JNode::ARR &&
            json_.node(qn).count <= MAX_STOPS;
  for (int c = ok ? json_.node(qn).child : -1; c >= 0; c = json_.node(c).next) {
    if (!json_.isInt(c)) { ok = false; break; }
    q[nq++] = (int)json_.node(c).num;
  }
  if (ok && twin_.onState(car, t, floor_, q, nq)) states_++;
  else errors_++;
}

}  // namespace sed
