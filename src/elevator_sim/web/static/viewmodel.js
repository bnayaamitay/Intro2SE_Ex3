// Pure helpers for the page: formatting, wording of a decision, interpolation and the hold queue.
// No DOM and no network, so it can be tested with a bare JavaScript engine.

const BASE_COLORS = ["#64d2ff", "#ffd60a", "#bf5af2", "#30d158", "#ff9f0a", "#ff6482"];

export function carColor(i) {
  if (i < BASE_COLORS.length) return BASE_COLORS[i];
  return hslToHex((i * 137.508) % 360, 0.72, 0.66);
}

function hslToHex(h, s, l) {
  const a = s * Math.min(l, 1 - l);
  const channel = (n) => {
    const k = (n + h / 30) % 12;
    const v = l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
    return Math.round(255 * v).toString(16).padStart(2, "0");
  };
  return `#${channel(0)}${channel(8)}${channel(4)}`;
}

export function fmtSeconds(s) {
  if (s === null || s === undefined) return "–";
  if (s >= 100) return `${Math.round(s)} s`;
  return `${s.toFixed(1)} s`;
}

// The simulated day starts at 07:00.
export function fmtClock(t) {
  const total = Math.floor(t) + 7 * 3600;
  const two = (n) => String(n).padStart(2, "0");
  return `${two(Math.floor(total / 3600) % 24)}:${two(Math.floor(total / 60) % 60)}:${two(total % 60)}`;
}

export function fmtSpan(t) {
  const s = Math.floor(t);
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

// Neighbouring floors of the building joined into [first, last] runs.
function floorRuns(floors, building) {
  const wanted = new Set(floors), runs = [];
  let open = null;
  for (const floor of building) {
    if (!wanted.has(floor)) open = null;
    else if (open) open[1] = floor;
    else runs.push(open = [floor, floor]);
  }
  return runs;
}

// "0, 10–20"; a range with a basement floor is written with a word: "-2 to 20".
export function fmtFloors(floors, building = floors) {
  return floorRuns(floors, building)
    .map(([a, b]) => (a === b ? String(a) : a < 0 ? `${a} to ${b}` : `${a}–${b}`)).join(", ");
}

// The [first, last] floors a car travels past but never stops at.
export function passedFloors(served, building) {
  const lo = Math.min(...served), hi = Math.max(...served);
  return floorRuns(building.filter((f) => f > lo && f < hi && !served.includes(f)), building);
}

// The line under a car's name: where it goes next, or where it waits for the next call.
export function carPlan(car) {
  if (car.queue.length) return `Next: ${car.queue.slice(0, 6).join(" · ")}${car.queue.length > 6 ? " …" : ""}`;
  return car.park === null || car.park === undefined ? "Idle" : `Parking at floor ${car.park}`;
}

export function sourceLabel(source) {
  return {
    python: "Computed by the Python twin",
    host: "Computed by the host C++ build",
    esp32: "Computed on the ESP32, reported by the board",
  }[source] || source;
}

export const MODES = {
  mci: { chip: "Marginal cost: lowest added cost wins", unit: "cost" },
  greedy: { chip: "Greedy: best own journey wins", unit: "cost" },
  nearest: { chip: "Nearest: shortest wait wins", unit: "s" },
  round_robin: { chip: "Round robin: cars take turns", unit: "cost" },
};

// The smallest round number (0.5, 1, 2, 5, 10, ...) that holds every gap: the full width of a bar.
export function barScale(gap) {
  for (let decade = 1; ; decade *= 10) {
    const step = [0.5, 1, 2, 5].map((s) => s * decade).find((s) => s >= gap);
    if (step !== undefined) return step;
  }
}

// How much a car is behind the winner, from the values as shown (one decimal).
function gapTo(car, winner) {
  if (car.score === null || !winner) return null;
  return Number(car.score.toFixed(1)) - Number(winner.score.toFixed(1));
}

function gapText(car, gap) {
  if (gap === null) return "";
  if (car.winner) return "best";
  if (Math.abs(gap) < 0.05) return "equal";
  return `${gap > 0 ? "+" : "−"}${Math.abs(gap).toFixed(1)}`;
}

// Why a car has no value. A car that serves the trip always has one, unless it was not asked: its turn has not
// come (round robin), it stopped reporting, or the table of passengers was full and no car was compared.
export function whyNoValue(d, served) {
  const missing = served ? [d.src, d.dst].filter((f) => !served.includes(f)) : [];
  if (missing.length) {
    return { value: "not eligible", detail: `Does not serve floor${missing.length > 1 ? "s" : ""} ${missing.join(" or ")}`,
      brief: `not at ${missing.join(", ")}` };
  }
  if (!served) return { value: "not eligible", detail: "No value was reported", brief: "no value" };
  if (d.mode === "round_robin") return { value: "not its turn", detail: "Serves both floors, another car is next", brief: "not its turn" };
  if (d.cars.every((c) => c.score === null)) {
    return { value: "not compared", detail: "Too many people to compare the cars", brief: "not compared" };
  }
  return { value: "skipped", detail: "Silent: this car stopped reporting", brief: "silent" };
}

// Cards (one per car) and one sentence, built only from the reported values and the floors each car serves.
export function describeDecision(d, specs = []) {
  const served = (id) => specs.find((s) => s.id === id)?.floors;
  const scored = d.cars.filter((c) => c.score !== null);
  const winner = scored.find((c) => c.id === d.winner);
  const unit = (MODES[d.mode] || MODES.mci).unit;
  const gaps = d.cars.map((c) => gapTo(c, winner));
  const compared = winner && scored.length > 1;
  const scale = compared ? barScale(Math.max(...gaps.map((g) => Math.abs(g ?? 0)))) : null;
  const cards = d.cars.map((c, i) => ({
    id: c.id,
    winner: c.id === d.winner,
    eligible: c.score !== null,
    unit: c.score === null ? "" : unit,
    fraction: scale && gaps[i] !== null ? Math.min(1, Math.abs(gaps[i]) / scale) : 0,
    gapText: gapText({ winner: c.id === d.winner }, gaps[i]),
    ...(c.score === null ? whyNoValue(d, served(c.id)) : {
      value: c.score.toFixed(1), detail: `wait ${fmtSeconds(c.wait)} · arrives ${fmtSeconds(c.journey)}`, brief: "" }),
  }));
  return { cards, sentence: sentence(d, scored), scale, unit };
}

// Returns [plain or emphasised parts]; emphasised parts are wrapped in an array.
function sentence(d, scored) {
  const winner = scored.find((c) => c.id === d.winner);
  if (!winner) return [[`${d.winner} takes the call.`], " Per-car values were not reported."];
  if (d.mode === "round_robin") {
    return [[`${d.winner} takes the call`], `: it is its turn. It arrives in ${fmtSeconds(winner.journey)}.`];
  }
  const rest = scored.filter((c) => c.id !== d.winner).sort((a, b) => a.score - b.score);
  const what = {
    mci: (c) => `adds ${c.score.toFixed(1)} of total cost`,
    greedy: (c) => `costs this passenger ${c.score.toFixed(1)}`,
    nearest: (c) => `picks up after ${fmtSeconds(c.wait)}`,
  }[d.mode];
  const head = [[`${d.winner} wins`], `: it ${what(winner)}.`];
  if (!rest.length) return [...head, " No other car can serve this trip."];
  const next = rest[0];
  const gap = Number(next.score.toFixed(1)) - Number(winner.score.toFixed(1));
  if (gap < 0.05) return [...head, ` ${next.id} is equal; the lower car number wins a tie.`];
  return [...head, ` Next best ${next.id} ${what(next)}, ${gap.toFixed(1)} more.`];
}

// Keeps each shown item on screen for at least minHold seconds; only the newest waits its turn.
export class HoldQueue {
  constructor(minHold = 1.2) {
    this.minHold = minHold;
    this.clear();
  }

  clear() {
    this.pending = null;
    this.since = -Infinity;
    this.skipped = 0;
  }

  push(item) {
    if (this.pending !== null) this.skipped += 1;
    this.pending = item;
  }

  next(now) {
    if (this.pending === null || now - this.since < this.minHold) return null;
    const item = this.pending;
    this.pending = null;
    this.since = now;
    return item;
  }
}

// Car positions between two snapshots; alpha in [0, 1].
export function interpolateCars(previous, current, alpha) {
  const a = Math.min(1, Math.max(0, alpha));
  return current.map((car, i) => {
    const old = previous && previous[i];
    if (!old) return car;
    return { ...car, y: old.y + (car.y - old.y) * a, door: old.door + (car.door - old.door) * a };
  });
}

// True when the simulation did not simply run on: a restart, or a jump to the next decision.
export function isLeap(previous, current, seconds) {
  if (!previous) return false;
  const passed = current.t - previous.t;
  return passed < 0 || passed > 1 + 2 * seconds * current.speed;
}

// What the eye sees of the cars. Positions follow the snapshots like a critically damped spring, so a car that is
// sent elsewhere in mid-air slows down and turns, and a leap in time becomes a short ride instead of a cut.
export class CarMotion {
  constructor() {
    this.cars = [];
    this.leapLeft = 0;
  }

  leap(seconds = 1.2) {
    this.leapLeft = seconds;
  }

  step(targets, dt) {
    const settle = this.leapLeft > 0 ? 0.3 : 0.08;
    this.leapLeft = Math.max(0, this.leapLeft - dt);
    this.cars = targets.map((target, i) => {
      const car = this.cars[i] || { y: target.y, v: 0, door: target.door };
      const { y, v } = follow(car.y, car.v, target.y, settle, dt);
      const there = Math.abs(target.y - y) < 0.2;            // doors never move between floors
      const door = car.door + ((there ? target.door : 0) - car.door) * (1 - Math.exp(-dt * 16));
      return { y, v, door };
    });
    return targets.map((target, i) => ({ ...target, y: this.cars[i].y, door: this.cars[i].door }));
  }
}

// One step of a critically damped spring (exact for a resting target); it never swings past the target.
function follow(y, v, target, settle, dt) {
  const w = 2 / settle, x = y - target, k = (v + w * x) * dt, fade = Math.exp(-w * dt);
  const next = target + (x + k) * fade;
  if (x !== 0 && (next - target) * x < 0) return { y: target, v: 0 };
  return { y: next, v: (v - w * k) * fade };
}

// On "Pick network" the wizard scans by itself once per connection, so the list is live; after a failure only
// Refresh scans again. Never after a join: a scan starts the shared way over, which is the user's choice.
export class AutoScan {
  done = false;

  observe(link) {
    if (link.state !== "connected") this.done = false;
  }

  take(link) {
    if (this.done || link.joined || link.busy || link.state !== "connected") return false;
    this.done = true;
    return true;
  }
}

// The line under the network list.
export function networksHint(link) {
  if (link.scan === "running") return "Scanning…";
  if (link.networks.length) return "";
  if (link.scan === "failed") return "The scan did not finish. Press Refresh to try again.";
  return link.scanned ? "The board sees no 2.4 GHz networks." : "";
}
