// The flat panels: decision board, elevator list, results, request file card, call pad and lists.
// File names and messages are inserted with textContent only.
import { MODES, carColor, carPlan, describeDecision, fmtFloors, fmtSeconds, fmtSpan, sourceLabel } from "./viewmodel.js";

export const $ = (id) => document.getElementById(id);

export function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

const text = (id, value) => {
  const node = $(id);
  if (node.textContent !== value) node.textContent = value;
};

// ------------------------------------------------------------------ decision board
export function emptyBoard() {
  for (const id of ["d-request", "d-mode", "d-source", "d-skipped", "d-scale"]) text(id, "");
  text("d-route", "Waiting for the first call");
  $("board").classList.add("idle");
  $("d-cars").classList.remove("dense");
  $("d-cars").replaceChildren();
  text("d-sentence", "Press play, load a request file, or pick a floor to make a call.");
}

export function showDecision(d, specs, skipped) {
  const { cards, sentence, scale, unit } = describeDecision(d, specs);
  const carIds = specs.map((s) => s.id);
  $("board").classList.remove("idle");
  text("d-scale", scale ? `Bar = gap to winner · full width = +${scale} ${unit}` : "");
  text("d-request", d.request);
  text("d-route", `Floor ${d.src} → ${d.dst}`);
  text("d-mode", (MODES[d.mode] || MODES.mci).chip);
  text("d-source", sourceLabel(d.source));
  text("d-skipped", skipped ? `${skipped} not shown at this speed` : "");
  const box = $("d-cars");
  box.classList.toggle("dense", carIds.length > 6);
  if (!cards.length) {
    box.replaceChildren(el("div", "board-empty", `${d.winner} chosen. Per-car values not reported.`));
  } else {
    box.replaceChildren(...cards.map((card, i) => carCard(card, carColor(carIds.indexOf(card.id)), i, cards.length)));
  }
  $("d-sentence").replaceChildren(...sentence.map((part) => (Array.isArray(part) ? el("strong", "", part[0]) : part)));
}

// The bars fill one car after another; the winner is marked from the start, together with the sentence.
function carCard(card, color, index, count) {
  const value = el("span", "cost", card.value);
  if (card.unit) value.append(el("em", "", card.unit));
  const fill = el("span", "bar-fill");
  fill.style.transitionDelay = `${index * Math.min(90, 500 / count)}ms`;
  const node = el("div", `car-card${card.winner ? " winner" : ""}${card.eligible || card.winner ? "" : " off"}`,
    el("div", "car-head", el("b", "", card.id), ...(card.winner ? [el("span", "tag", "WINNER")] : []), value),
    el("div", "gap", el("span", "bar-track", fill), el("span", "gap-value", card.gapText)),
    el("div", "detail", card.detail), el("div", "brief", card.brief));
  node.title = `${card.id}: ${card.detail}`;
  node.style.setProperty("--car", color);
  requestAnimationFrame(() => requestAnimationFrame(() => { fill.style.transform = `scaleX(${card.fraction})`; }));
  return node;
}

// ------------------------------------------------------------------ elevators and results
export function buildFleet(cars, building) {
  $("fleet").classList.toggle("compact", cars.length > 6);
  $("fleet").classList.toggle("tiny", cars.length > 10);
  $("fleet").replaceChildren(...cars.map((car, i) => {
    const node = el("div", "", el("b", "", car.id), el("span", ""), el("strong", ""), el("small", "plan"),
      el("small", "floors", el("em", "", "Floors "), fmtFloors(car.floors, building)), el("i", "", el("u", "")));
    node.style.setProperty("--car", carColor(i));
    return node;
  }));
}

export function updateFleet(cars) {
  [...$("fleet").children].forEach((node, i) => {
    const car = cars[i];
    const [, where, load, next, , meter] = node.children;
    meter.firstChild.style.transform = `scaleX(${Math.min(1, car.load / car.cap)})`;
    const floor = Math.round(car.y);
    const arrow = car.dir > 0 ? "▲" : car.dir < 0 ? "▼" : "";
    const set = (target, value) => { if (target.textContent !== value) target.textContent = value; };
    set(where, `${arrow} ${floor}`);
    set(load, `${car.load}/${car.cap}`);
    set(next, carPlan(car));
  });
}

export function updateMetrics(m) {
  text("m-wait", fmtSeconds(m.wait_avg));
  text("m-journey", fmtSeconds(m.journey_avg));
  text("m-max", m.delivered || m.wait_max ? fmtSeconds(m.wait_max) : "–");
  text("m-done", String(m.delivered));
  text("m-now", `${m.waiting} · ${m.riding}`);
}

// ------------------------------------------------------------------ request file card
export function showCsv(view) {
  for (const name of ["empty", "error", "preview", "running"]) $(`csv-${name}`).hidden = name !== view;
}

export function csvError(result) {
  text("err-title", result.line ? `Line ${result.line} of ${result.name}` : result.name);
  text("err-text", result.error);
  text("err-hint", result.hint || "");
  showCsv("error");
}

export function csvPreview(result) {
  text("pv-name", result.name);
  text("pv-info", `${result.count} requests · ${fmtSpan(result.t0)} to ${fmtSpan(result.t1)} · valid`);
  $("pv-rows").replaceChildren(...result.rows.slice(0, 5).map((r) =>
    el("tr", "", ...[r.request_id, r.time_s.toFixed(2), String(r.src), String(r.dst)].map((v) => el("td", "", v)))));
  showCsv("preview");
}

export function csvRunning(file, delivered) {
  text("run-name", file.name);
  text("run-info", `${Math.min(delivered, file.count)} of ${file.count} requests delivered`);
  $("run-bar").style.transform = `scaleX(${Math.min(1, delivered / file.count)})`;
}

// ------------------------------------------------------------------ lists
export function addHistory(d, carIds, onPick) {
  const winner = el("b", "", d.winner);
  winner.style.setProperty("--car", carColor(carIds.indexOf(d.winner)));
  const item = el("li", "history", el("time", "", fmtSpan(d.t)), `${d.request} · ${d.src} → ${d.dst}`, winner);
  item.addEventListener("click", () => onPick(d));
  prepend($("history"), item, 20);
}

export function addActivity(entry) {
  prepend($("activity"), el("li", entry.kind, el("time", "", fmtSpan(entry.t)), entry.text), 60);
}

function prepend(list, item, limit) {
  list.prepend(item);
  while (list.children.length > limit) list.lastChild.remove();
}
