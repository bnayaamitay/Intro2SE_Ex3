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

// Cards (one per car) and one sentence, built only from the reported values.
export function describeDecision(d) {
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
    value: c.score === null ? (d.mode === "round_robin" ? "not its turn" : "not eligible") : c.score.toFixed(1),
    unit: c.score === null ? "" : unit,
    fraction: scale && gaps[i] !== null ? Math.min(1, Math.abs(gaps[i]) / scale) : 0,
    gapText: gapText({ winner: c.id === d.winner }, gaps[i]),
    detail: c.score === null ? "" : `wait ${fmtSeconds(c.wait)} · arrives ${fmtSeconds(c.journey)}`,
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
