// See planner.h. Keep the arithmetic order identical to the Python reference so
// that floating-point results match bit-for-bit (compile with -ffp-contract=off).
#include "planner.h"

#include <math.h>

namespace sed {

static const double EPS = 1e-9;
static const double TIE_EPS = 1e-9;
static const double INF = 1e300;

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

// ------------------------------------------------------------------ planning
namespace {

struct VStop {
  int floor;
  int orig;       // index into car's plan, -1 for a brand-new stop
  bool addPick;   // new passenger boards here
  bool addDrop;   // new passenger alights here
};

struct Eval {
  bool feasible = false;
  double cost = INF, end = INF, board = -1, arrival = -1;
};

inline double fair(double wait, const Params& p) {
  double over = wait - p.fair_threshold;
  return over > 0 ? p.fair_weight * over * over : 0.0;
}

struct Evaluator {
  const World& w;
  const Car& car;
  const Params& p;
  int newIdx;
  int up = 0, down = 0;
  double cost = 0;
  double board = -1, arrival = -1;

  Evaluator(const World& w_, const Car& c, const Params& p_, int n)
      : w(w_), car(c), p(p_), newIdx(n) {}

  const Stop& orig(int k) const { return w.stops[car.st_off + k]; }

  void alight(int pi, double T, bool isNew) {
    const Pax& x = w.pax[pi];
    if (x.dir > 0) up--; else down--;
    cost += p.w_ride * T;
    if (isNew) arrival = T;
  }
  void boardPax(int pi, double T, bool isNew) {
    const Pax& x = w.pax[pi];
    if (x.dir > 0) up++; else down++;
    double wt = T - x.treq;
    cost += p.w_wait * wt + fair(wt, p) - p.w_ride * T;
    if (isNew) board = T;
  }
  // Alight then board, original passengers first then the new one.
  bool process(double T, const VStop& vs) {
    if (vs.orig >= 0) {
      const Stop& s = orig(vs.orig);
      for (int i = 0; i < s.ndr; i++) alight(w.refs[s.dr_off + i], T, false);
    }
    if (vs.addDrop) alight(newIdx, T, true);
    if (vs.orig >= 0) {
      const Stop& s = orig(vs.orig);
      for (int i = 0; i < s.npk; i++) boardPax(w.refs[s.pk_off + i], T, false);
    }
    if (vs.addPick) boardPax(newIdx, T, true);
    return up >= 0 && down >= 0 && up + down <= p.capacity;
  }
  int nd(const VStop& vs) const { return (vs.orig >= 0 ? orig(vs.orig).ndr : 0) + (vs.addDrop ? 1 : 0); }
  int nb(const VStop& vs) const { return (vs.orig >= 0 ? orig(vs.orig).npk : 0) + (vs.addPick ? 1 : 0); }
  double dwell(int na, int nbd) const {
    double d = na * p.t_alight + nbd * p.t_board;
    return d > p.min_dwell ? d : p.min_dwell;
  }

  Eval run(const VStop* plan, int n) {
    Eval out;
    double h = p.floor_height, now = w.now;
    for (int i = 0; i < car.non; i++) {
      const Pax& x = w.pax[w.refs[car.on_off + i]];
      if (x.dir > 0) up++; else down++;
      double tb = x.tboard >= 0 ? x.tboard : now;
      double wt = tb - x.treq;
      cost += p.w_wait * wt + fair(wt, p) - p.w_ride * tb;
    }
    double t = now, x = car.x, v = car.v;
    int k0 = 0;
    if (car.phase == DOOR_OPENING || car.phase == DWELL || car.phase == DOOR_CLOSING) {
      if (n == 0 || plan[0].floor != car.floor) return out;
      int ndd = nd(plan[0]), nbb = nb(plan[0]);
      if (car.phase == DOOR_OPENING) {
        double T = car.phase_end;
        if (!process(T, plan[0])) return out;
        t = T + dwell(ndd, nbb) + p.t_close;
      } else if (car.phase == DWELL) {
        if (!process(now, plan[0])) return out;
        t = car.phase_end + ndd * p.t_alight + nbb * p.t_board + p.t_close;
      } else {
        if (ndd || nbb) {
          double frac = 1.0;
          if (p.t_close > 0) {
            frac = (now - car.phase_start) / p.t_close;
            if (frac > 1.0) frac = 1.0;
          }
          double T = now + frac * p.t_open;
          if (!process(T, plan[0])) return out;
          t = T + dwell(ndd, nbb) + p.t_close;
        } else {
          t = car.phase_end;
        }
      }
      x = car.floor * h;
      v = 0.0;
      k0 = 1;
    }
    for (int k = k0; k < n; k++) {
      double tx = plan[k].floor * h;
      if (p.monotone && (up || down)) {
        int dirs[2];
        int nd2 = leg_directions(x, v, tx, p.accel, dirs);
        for (int j = 0; j < nd2; j++)
          if ((dirs[j] > 0 && down) || (dirs[j] < 0 && up)) return out;
      }
      t += travel_time(x, v, tx, p.vmax, p.accel);
      x = tx;
      v = 0.0;
      double T = t + p.t_open;
      int ndd = nd(plan[k]), nbb = nb(plan[k]);
      if (!process(T, plan[k])) return out;
      t = T + dwell(ndd, nbb) + p.t_close;
    }
    if (up || down) return out;
    cost += p.w_route_end * (t - now);
    out.feasible = true;
    out.cost = cost;
    out.end = t;
    out.board = board;
    out.arrival = arrival;
    return out;
  }
};

Eval evaluate(const World& w, const Car& car, const Params& p, const VStop* plan, int n, int newIdx) {
  Evaluator e(w, car, p, newIdx);
  return e.run(plan, n);
}

// Best insertion inside one car; returns false if no feasible insertion.
bool best_in_car(const World& w, const Car& car, const Params& p, int newIdx, int mode, Result& best,
                 uint32_t& evals) {
  const Pax& np = w.pax[newIdx];
  if (!p.serves(np.src) || !p.serves(np.dst)) return false;
  int n = car.nst;
  if (n + 2 > MAX_PLAN) return false;
  VStop base[MAX_PLAN];
  for (int k = 0; k < n; k++) base[k] = {w.stops[car.st_off + k].floor, k, false, false};
  Eval b = evaluate(w, car, p, base, n, -1);
  evals++;
  double baseCost = b.feasible ? b.cost : 0.0;
  bool serving = car.phase == DOOR_OPENING || car.phase == DWELL || car.phase == DOOR_CLOSING;
  int lo = serving ? 1 : 0;
  bool found = false;
  double bestScore = INF;

  // pickup options: merges first (index order), then new stops (index order)
  for (int pass = 0; pass < 2; pass++) {
    int limit = pass == 0 ? n : n + 1;
    for (int pi = (pass == 0 ? 0 : lo); pi < limit; pi++) {
      bool pmerge = pass == 0;
      if (pmerge && base[pi].floor != np.src) continue;
      if (!pmerge && ((pi > 0 && base[pi - 1].floor == np.src) || (pi < n && base[pi].floor == np.src)))
        continue;
      VStop p1[MAX_PLAN];
      int m = 0;
      for (int k = 0; k < n; k++) {
        if (!pmerge && k == pi) p1[m++] = {np.src, -1, true, false};
        p1[m] = base[k];
        if (pmerge && k == pi) p1[m].addPick = true;
        m++;
      }
      if (!pmerge && pi == n) p1[m++] = {np.src, -1, true, false};

      for (int pass2 = 0; pass2 < 2; pass2++) {
        int limit2 = pass2 == 0 ? m : m + 1;
        for (int dj = pi + 1; dj < limit2; dj++) {
          bool dmerge = pass2 == 0;
          if (dmerge && p1[dj].floor != np.dst) continue;
          if (!dmerge && (p1[dj - 1].floor == np.dst || (dj < m && p1[dj].floor == np.dst))) continue;
          VStop p2[MAX_PLAN];
          int q = 0;
          for (int k = 0; k < m; k++) {
            if (!dmerge && k == dj) p2[q++] = {np.dst, -1, false, true};
            p2[q] = p1[k];
            if (dmerge && k == dj) p2[q].addDrop = true;
            q++;
          }
          if (!dmerge && dj == m) p2[q++] = {np.dst, -1, false, true};

          Eval ev = evaluate(w, car, p, p2, q, newIdx);
          evals++;
          if (!ev.feasible) continue;
          double marginal = ev.cost - baseCost;
          double score;
          if (mode == MODE_MARGINAL) {
            score = marginal;
          } else if (mode == MODE_SELFISH) {
            double wt = ev.board - np.treq;
            score = p.w_wait * wt + p.w_ride * (ev.arrival - ev.board) + fair(wt, p);
          } else {
            score = ev.board - np.treq;
          }
          if (!found || score < bestScore - TIE_EPS) {
            found = true;
            bestScore = score;
            best.ok = true;
            best.car = car.id;
            best.pidx = pi;
            best.pmerge = pmerge;
            best.didx = dj;
            best.dmerge = dmerge;
            best.score = score;
            best.marginal = marginal;
            best.board = ev.board;
            best.arrival = ev.arrival;
          }
        }
      }
    }
  }
  return found;
}

}  // namespace

Result dispatch(const World& w, const Params* params, int newIdx, int mode, int onlyCar, CarScore* trace) {
  Result best;
  uint32_t evals = 0;
  for (int c = 0; c < w.ncars; c++) {
    const Car& car = w.cars[c];
    if (trace) trace[c] = CarScore();
    if (onlyCar >= 0 && car.id != onlyCar) continue;
    Result r;
    if (!best_in_car(w, car, params[car.id], newIdx, mode, r, evals)) continue;
    if (trace) trace[c] = {true, r.score, r.marginal, r.board, r.arrival};
    if (!best.ok || r.score < best.score - TIE_EPS) best = r;
  }
  best.evaluations = evals;
  return best;
}

}  // namespace sed
