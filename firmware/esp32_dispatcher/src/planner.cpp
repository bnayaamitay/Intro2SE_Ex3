// See planner.h. Keep the arithmetic order identical to the Python reference so
// that floating-point results match bit-for-bit (compile with -ffp-contract=off).
#include "planner.h"

#include <math.h>

namespace sed {

static const double EPS = 1e-9;
static const double TIE_EPS = 1e-9;

double rest_to_rest_time(double distance, double vmax, double accel) {
  double d = fabs(distance);
  if (d <= EPS) return 0.0;
  double d_full = vmax * vmax / accel;
  if (d >= d_full) return 2.0 * vmax / accel + (d - d_full) / vmax;
  return 2.0 * sqrt(d / accel);
}

static double stopping_position(double x0, double v0, double accel) {
  if (fabs(v0) <= EPS) return x0;
  return x0 + copysign(v0 * v0 / (2.0 * accel), v0);
}

double travel_time(double x0, double v0, double target, double vmax, double accel) {
  double dx = target - x0;
  if (fabs(v0) <= EPS) return rest_to_rest_time(dx, vmax, accel);
  double s = dx > 0 ? 1.0 : -1.0;
  double u = v0 * s;
  double d = fabs(dx);
  double brake = u * u / (2.0 * accel);
  if (u > 0 && brake <= d + EPS) {
    double vp = sqrt(accel * d + u * u / 2.0);
    if (vp <= vmax) return (vp - u) / accel + vp / accel;
    double d_acc = (vmax * vmax - u * u) / (2.0 * accel);
    double d_dec = vmax * vmax / (2.0 * accel);
    return (vmax - u) / accel + (d - d_acc - d_dec) / vmax + vmax / accel;
  }
  double t_brake = fabs(v0) / accel;
  double x_stop = x0 + copysign(v0 * v0 / (2.0 * accel), v0);
  return t_brake + rest_to_rest_time(target - x_stop, vmax, accel);
}

int leg_directions(double x0, double v0, double target, double accel, int out[2]) {
  double dx = target - x0;
  if (fabs(v0) <= EPS) {
    if (fabs(dx) <= EPS) return 0;
    out[0] = dx > 0 ? 1 : -1;
    return 1;
  }
  int s = dx > 0 ? 1 : -1;
  double u = v0 * s;
  if (u > 0 && u * u / (2.0 * accel) <= fabs(dx) + EPS) {
    out[0] = s;
    return 1;
  }
  int dv = v0 > 0 ? 1 : -1;
  double back = target - stopping_position(x0, v0, accel);
  out[0] = dv;
  if (fabs(back) <= EPS) return 1;
  out[1] = back > 0 ? 1 : -1;
  return 2;
}

int32_t rounded(double value) { return (int32_t)floor(value + 0.5); }

// ------------------------------------------------------------------ planning
namespace {

inline double max2(double a, double b) { return b > a ? b : a; }

inline double fair(double wait, const Params& p) {
  double over = wait - p.fair_threshold;
  return over > 0 ? p.fair_weight * over * over : 0.0;
}

inline double dwell(const Params& p, int n_alight, int n_board) {
  return max2(p.min_dwell, n_alight * p.t_alight + n_board * p.t_board);
}

inline double leg(const Params& p, int a, int b) {
  int d = a > b ? a - b : b - a;
  return d < p.nlegs ? p.leg_s[d] : rest_to_rest_time(d, p.vmax, p.accel);
}

// (exchange, leave) time of the stop where the doors are in use now.
void stop_in_service(const Car& car, const Params& p, double now, int n_alight, int n_board, double* opened,
                     double* left) {
  if (car.phase == DWELL) {
    *opened = now;
    *left = car.phase_end + n_alight * p.t_alight + n_board * p.t_board + p.t_close;
    return;
  }
  if (car.phase == DOOR_OPENING) {
    *opened = car.phase_end;
  } else if (n_alight || n_board) {   // the closing doors open again
    double closed = 1.0;
    if (p.t_close > 0) {
      closed = (now - car.phase_start) / p.t_close;
      if (closed > 1.0) closed = 1.0;
    }
    *opened = now + closed * p.t_open;
  } else {
    *opened = now;
    *left = car.phase_end;
    return;
  }
  *left = *opened + dwell(p, n_alight, n_board) + p.t_close;
}

// Working memory of the search, one entry per stop of the plan (plus one).
struct Scratch {
  double exchange[MAX_STOPS];   // doors open, people move
  double leave[MAX_STOPS];      // doors closed again
  double rate[MAX_STOPS + 1];   // cost per second of delay of the stops k, k+1, ...
  uint8_t load[MAX_STOPS];      // people on board when the car leaves each stop
};
Scratch scratch;

// One forward pass over a car's plan: when it is where, who is delayed, and how full it is
// (Python: _Route, _Delays and _loads).
struct Route {
  const World& w;
  const Car& car;
  const Params& p;
  const Stop* plan;
  int n;
  bool serving;

  Route(const World& w_, const Car& c, const Params& p_)
      : w(w_), car(c), p(p_), plan(w_.stops + c.st_off), n(c.nst), serving(in_door_phase(c.phase)) {
    for (int k = 0; k < n; k++) {
      if (k == 0 && serving) {
        stop_in_service(car, p, w.now, plan[0].ndr, plan[0].npk, &scratch.exchange[0], &scratch.leave[0]);
      } else {
        double opened = reach(k, plan[k].floor);
        scratch.exchange[k] = opened;
        scratch.leave[k] = opened + dwell(p, plan[k].ndr, plan[k].npk) + p.t_close;
      }
    }
  }

  double end() const { return n ? scratch.leave[n - 1] : w.now; }

  // Door-open time at `floor` when the car goes there after the first `i` stops.
  double reach(int i, int floor) const {
    if (i) return scratch.leave[i - 1] + leg(p, plan[i - 1].floor, floor) + p.t_open;
    return w.now + travel_time(car.x, car.v, (double)floor, p.vmax, p.accel) + p.t_open;
  }

  // (exchange, leave) time of stop `i` with one more person boarding there.
  void join(int i, double* opened, double* left) const {
    if (i == 0 && serving) {
      stop_in_service(car, p, w.now, plan[0].ndr, plan[0].npk + 1, opened, left);
      return;
    }
    *opened = scratch.exchange[i];
    *left = *opened + dwell(p, plan[i].ndr, plan[i].npk + 1) + p.t_close;
  }

  double wait(int k, int j) const { return scratch.exchange[k] - w.pax[w.refs[plan[k].pk_off + j]].treq; }

  // Loads and delay costs; needed only for the insertion search. Returns the longest predicted wait.
  double prepare() const {
    int load = car.non;
    for (int k = 0; k < n; k++) {
      load += plan[k].npk - plan[k].ndr;
      scratch.load[k] = (uint8_t)load;
    }
    double longest = 0.0;
    scratch.rate[n] = 0.0;
    for (int k = n - 1; k >= 0; k--) {
      scratch.rate[k] = scratch.rate[k + 1] + p.w_ride * plan[k].ndr + (p.w_wait - p.w_ride) * plan[k].npk;
      for (int j = 0; j < plan[k].npk; j++) longest = max2(longest, wait(k, j));
    }
    return longest;
  }

  // The stops first..second-1 are `d1` late, the stops from `second` on `d2`. `longest` only decides whether
  // the fairness terms can differ from zero, so the longest wait of the whole plan gives the same sum.
  double delay_cost(int first, double d1, int second, double d2, double longest) const {
    const double* rate = scratch.rate;
    double cost = d1 * (rate[first] - rate[second]) + d2 * rate[second];
    if (longest + max2(max2(0.0, d1), d2) > p.fair_threshold) {
      for (int k = first; k < n; k++) {
        double delay = k < second ? d1 : d2;
        for (int j = 0; j < plan[k].npk; j++) {
          double wt = wait(k, j);
          cost += fair(wt + delay, p) - fair(wt, p);
        }
      }
    }
    return cost;
  }
};

inline int oldest_pickup(int n) { return n + 1 > PICKUP_POSITIONS ? n + 1 - PICKUP_POSITIONS : 0; }

// Is a new stop at `src` in front of stop `i` allowed? Not next to a stop that it could join.
inline bool new_stop_fits(const Stop* plan, int n, int i, int src) {
  return !((i > 0 && plan[i - 1].floor == src) || (i < n && plan[i].floor == src));
}

inline double score_of(int mode, double marginal, double own, double wait) {
  return mode == MODE_MARGINAL ? marginal : mode == MODE_SELFISH ? own : wait;
}

// Keeps the first of equally good insertions.
inline void keep_better(Result& best, double score, double marginal, double board, double arrival, int pidx,
                        bool pmerge, int didx, bool dmerge) {
  if (best.ok && !(score < best.score - TIE_EPS)) return;
  best.ok = true;
  best.pidx = pidx; best.pmerge = pmerge; best.didx = didx; best.dmerge = dmerge;
  best.score = score; best.marginal = marginal; best.board = board; best.arrival = arrival;
}

// Python: best_insertion. O(n^2): every candidate is priced from the one forward pass.
Result best_insertion(const World& w, const Car& car, const Params& p, const Pax& np, int mode, double mu) {
  Result best;
  Route route(w, car, p);
  const double longest = route.prepare();
  const Stop* plan = route.plan;
  const double *exchange = scratch.exchange, *leave = scratch.leave;
  const uint8_t* load = scratch.load;
  const int n = route.n, src = np.src, dst = np.dst;
  const double old_end = route.end();

  for (int joins = 1; joins >= 0; joins--) {   // first join a stop, then new stops
    int i = oldest_pickup(n);
    if (!joins && route.serving && i < 1) i = 1;
    for (; i < (joins ? n : n + 1); i++) {
      if (joins ? plan[i].floor != src : !new_stop_fits(plan, n, i, src)) continue;
      // d1: delay of the stops first, first+1, ... caused by the pickup
      double board, left, d1;
      int first;
      if (joins) {
        route.join(i, &board, &left);
        first = i + 1;
        d1 = left - leave[i];
      } else {
        if ((i ? load[i - 1] : car.non) >= p.capacity) continue;
        board = route.reach(i, src);
        left = board + dwell(p, 0, 1) + p.t_close;
        first = i;
        d1 = i < n ? left + leg(p, src, plan[i].floor) + p.t_open - exchange[i] : 0.0;
      }
      int full = i;                            // get off there at the latest
      while (full < n && load[full] < p.capacity) full++;
      const double wait = board - np.treq;

      for (int leaves = 1; leaves >= 0; leaves--) {   // leave with others, then at a new stop
        int stop = leaves ? (full + 1 < n ? full + 1 : n) : full + 1;
        for (int j = first; j < stop; j++) {
          // d2: delay of the stops second, second+1, ... caused by the pickup and the drop-off
          double arrival, end, d2;
          int second;
          if (leaves) {
            if (plan[j].floor != dst) continue;
            arrival = exchange[j] + d1;
            second = j + 1;
            d2 = d1 + (dwell(p, plan[j].ndr + 1, plan[j].npk) - dwell(p, plan[j].ndr, plan[j].npk));
            end = leave[n - 1] + d2;
          } else {
            if ((j > first && plan[j - 1].floor == dst) || (j < n && plan[j].floor == dst)) continue;
            double departure = j == first ? left : leave[j - 1] + d1;
            int start = j == first ? src : plan[j - 1].floor;
            arrival = departure + leg(p, start, dst) + p.t_open;
            end = arrival + dwell(p, 1, 0) + p.t_close;
            second = j;
            d2 = 0.0;
            if (j < n) {
              d2 = end + leg(p, dst, plan[j].floor) + p.t_open - exchange[j];
              end = leave[n - 1] + d2;
            }
          }
          double own = p.w_wait * wait + p.w_ride * (arrival - board) + fair(wait, p);
          double marginal = route.delay_cost(first, d1, second, d2, longest) + own + mu * (end - old_end);
          keep_better(best, score_of(mode, marginal, own, wait), marginal, board, arrival, i, joins,
                      joins ? j : j + 1, leaves);
        }
      }
    }
  }
  return best;
}

// ------------------------------------------------------- brute force (only for monotone_ride)

// A car's plan with the new passenger's pickup at `pidx` and drop-off at `didx` (or without them: -1).
struct Candidate {
  const Stop* plan;
  int n;
  int newIdx = -1;
  int pidx = -1, didx = -1;
  bool pmerge = true, dmerge = true;

  struct View { int floor; const Stop* old; bool pick, drop; };

  int size() const { return n + !pmerge + !dmerge; }
  View at(int k, int src, int dst) const {
    if (!dmerge && k == didx) return {dst, nullptr, false, true};
    bool drop = dmerge && k == didx;
    if (!dmerge && k > didx) k--;
    if (!pmerge && k == pidx) return {src, nullptr, true, false};
    bool pick = pmerge && k == pidx;
    if (!pmerge && k > pidx) k--;
    return {plan[k].floor, &plan[k], pick, drop};
  }
};

struct Eval {
  bool feasible = false;
  double cost = 0, board = -1, arrival = -1;
};

// Python: evaluate. Simulates a candidate plan from start to end.
struct Evaluator {
  const World& w;
  const Car& car;
  const Params& p;
  const Candidate& cand;
  int up = 0, down = 0;
  double cost = 0, board = -1, arrival = -1;

  int& riders(const Pax& x) { return x.dst > x.src ? up : down; }

  void alight(int pi, double T) {
    riders(w.pax[pi])--;
    cost += p.w_ride * T;
  }
  void boardPax(int pi, double T) {
    const Pax& x = w.pax[pi];
    riders(x)++;
    double wt = T - x.treq;
    cost += p.w_wait * wt + fair(wt, p) - p.w_ride * T;
  }
  // Alight then board, original passengers first, then the new one.
  bool process(double T, const Candidate::View& s) {
    if (s.old) for (int i = 0; i < s.old->ndr; i++) alight(w.refs[s.old->dr_off + i], T);
    if (s.drop) { alight(cand.newIdx, T); arrival = T; }
    if (s.old) for (int i = 0; i < s.old->npk; i++) boardPax(w.refs[s.old->pk_off + i], T);
    if (s.pick) { boardPax(cand.newIdx, T); board = T; }
    return up >= 0 && down >= 0;
  }

  Eval run(double mu) {
    Eval out;
    const double now = w.now;
    const int n = cand.size();
    const int src = cand.newIdx >= 0 ? w.pax[cand.newIdx].src : 0, dst = cand.newIdx >= 0 ? w.pax[cand.newIdx].dst : 0;
    for (int i = 0; i < car.non; i++) {
      const Pax& x = w.pax[w.refs[car.on_off + i]];
      riders(x)++;
      double wt = x.tboard - x.treq;
      cost += p.w_wait * wt + fair(wt, p) - p.w_ride * x.tboard;
    }
    double t = now, x = car.x, v = car.v;
    for (int k = 0; k < n; k++) {
      Candidate::View s = cand.at(k, src, dst);
      int nd = (s.old ? s.old->ndr : 0) + s.drop, nb = (s.old ? s.old->npk : 0) + s.pick;
      double opened, left;
      if (k == 0 && in_door_phase(car.phase)) {
        if (s.floor != car.floor) return out;
        stop_in_service(car, p, now, nd, nb, &opened, &left);
      } else {
        double tx = (double)s.floor;
        if (p.monotone && (up || down)) {
          int dirs[2];
          int turns = leg_directions(x, v, tx, p.accel, dirs);
          for (int j = 0; j < turns; j++)
            if ((dirs[j] > 0 && down) || (dirs[j] < 0 && up)) return out;
        }
        t += travel_time(x, v, tx, p.vmax, p.accel);
        opened = t + p.t_open;
        left = opened + dwell(p, nd, nb) + p.t_close;
      }
      if (!process(opened, s)) return out;
      t = left;
      x = (double)s.floor;
      v = 0.0;
    }
    if (up || down) return out;   // someone never gets off
    cost += mu * (t - now);
    out.feasible = true;
    out.cost = cost;
    out.board = board;
    out.arrival = arrival;
    return out;
  }
};

Eval evaluate(const World& w, const Car& car, const Params& p, const Candidate& cand, double mu) {
  Evaluator e{w, car, p, cand};
  return e.run(mu);
}

// Python: brute_force_insertion. Handles the constraint that nobody rides away from their target.
Result brute_force_insertion(const World& w, const Car& car, const Params& p, int newIdx, int mode, double mu) {
  Result best;
  const Pax& np = w.pax[newIdx];
  const Stop* plan = w.stops + car.st_off;
  const int n = car.nst;
  Eval base = evaluate(w, car, p, Candidate{plan, n}, mu);
  const double baseCost = base.feasible ? base.cost : 0.0;
  Route(w, car, p).prepare();
  auto load_before = [&](int k) { return k ? (int)scratch.load[k - 1] : (int)car.non; };   // on arrival at stop k

  for (int joins = 1; joins >= 0; joins--) {
    int i = oldest_pickup(n);
    if (!joins && in_door_phase(car.phase) && i < 1) i = 1;
    for (; i < (joins ? n : n + 1); i++) {
      if (joins ? plan[i].floor != np.src : !new_stop_fits(plan, n, i, np.src)) continue;
      Candidate with_pickup{plan, n, newIdx, i, -1, joins != 0, true};
      const int m = with_pickup.size();
      auto floor_at = [&](int k) { return with_pickup.at(k, np.src, np.dst).floor; };
      for (int leaves = 1; leaves >= 0; leaves--) {
        for (int dj = i + 1; dj < (leaves ? m : m + 1); dj++) {
          if (leaves ? floor_at(dj) != np.dst
                     : floor_at(dj - 1) == np.dst || (dj < m && floor_at(dj) == np.dst)) continue;
          bool fits = true;
          for (int k = joins ? i + 1 : i; k <= (joins ? dj : dj - 1); k++) fits = fits && load_before(k) < p.capacity;
          if (!fits) continue;
          Candidate cand = with_pickup;
          cand.didx = dj;
          cand.dmerge = leaves != 0;
          Eval ev = evaluate(w, car, p, cand, mu);
          if (!ev.feasible) continue;
          double wait = ev.board - np.treq;
          double own = p.w_wait * wait + p.w_ride * (ev.arrival - ev.board) + fair(wait, p);
          double marginal = ev.cost - baseCost;
          keep_better(best, score_of(mode, marginal, own, wait), marginal, ev.board, ev.arrival, i, joins, dj, leaves);
        }
      }
    }
  }
  return best;
}

}  // namespace

Result dispatch(const World& w, const Params* params, int newIdx, int mode, double mu, uint32_t skip, int onlyCar,
                CarScore* trace) {
  Result best;
  const Pax& np = w.pax[newIdx];
  for (int c = 0; c < w.ncars; c++) {
    if (trace) trace[c] = CarScore();
    if ((skip >> c & 1u) || (onlyCar >= 0 && c != onlyCar)) continue;
    const Params& p = params[c];
    if (!p.serves(np.src) || !p.serves(np.dst)) continue;
    Result r = p.monotone ? brute_force_insertion(w, w.cars[c], p, newIdx, mode, mu)
                          : best_insertion(w, w.cars[c], p, np, mode, mu);
    if (!r.ok) continue;
    r.car = c;
    if (trace) trace[c] = {true, r.score, r.marginal, r.board, r.arrival};
    if (!best.ok || r.score < best.score - TIE_EPS) best = r;
  }
  return best;
}

double plan_end_time(const World& w, int c, const Params& p) { return Route(w, w.cars[c], p).end(); }

}  // namespace sed
