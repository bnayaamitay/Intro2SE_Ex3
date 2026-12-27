// Page wiring: event stream in, commands out, and the animation loop.
import {
  $, addActivity, addHistory, buildFleet, csvError, csvPreview, csvRunning, el, emptyBoard,
  showCsv, showDecision, updateFleet, updateMetrics,
} from "./panels.js";
import { openSheet, updateLink, updateLinkFromState, wireConnect } from "./connect.js";
import { BuildingScene } from "./scene.js";
import { CarMotion, HoldQueue, carColor, fmtClock, interpolateCars, isLeap } from "./viewmodel.js";

const token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
const queue = new HoldQueue(1.2);
const motion = new CarMotion();
const calm = matchMedia("(prefers-reduced-motion: reduce)");
let hello, scene, state, previous, stateAt = 0, gap = 0.05, from = 0, previewId = null, csvView = "empty", drawnAt = 0;

// ------------------------------------------------------------------ server
async function request(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Token": token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    throw new Error(answer.error || `request failed (${response.status})`);
  }
  return response;
}

const post = async (path, body) => (await request(path, body)).json();

let toastTimer = 0;
function toast(message, ms = 4000) {
  $("toast").textContent = message;
  $("toast").hidden = !message;
  clearTimeout(toastTimer);
  if (message) toastTimer = setTimeout(() => { $("toast").hidden = true; }, ms);
}

const command = (op, value) => post("/api/sim", { op, value }).catch((error) => toast(error.message));

async function listen() {
  for (;;) {
    try {
      const reader = (await request("/api/events")).body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop();
        for (const block of blocks) {
          const match = block.match(/^event: (\w+)\ndata: (.*)$/s);
          if (match) handlers[match[1]]?.(JSON.parse(match[2]));
        }
      }
    } catch (error) {
      console.warn(error);
    }
    setPill("error", "No answer from the simulator");
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

const handlers = {
  hello: onHello,
  state: onState,
  reset: clearRun,
  decision: (d) => {
    queue.push(d);
    addHistory(d, carIds(), (old) => showDecision(old, hello.cars, queue.skipped));
  },
  log: addActivity,
  link: updateLink,
};

// ------------------------------------------------------------------ incoming
const carIds = () => hello.cars.map((c) => c.id);

function onHello(data) {
  const first = !hello;
  hello = data;
  $("building").textContent = data.building;
  document.title = `${data.building} · Destination Dispatch`;
  const options = (id, values, label) => $(id).replaceChildren(...values.map((v) => new Option(label(v), v)));
  const names = { mci: "Marginal cost", greedy: "Greedy", nearest: "Nearest car", round_robin: "Round robin" };
  options("algorithm", data.algorithms, (v) => names[v] || v);
  options("traffic", data.presets, (v) => (v === "off" ? "Off" : v.replace("_", " ").replace(/^./, (c) => c.toUpperCase())));
  buildFleet(data.cars, data.floors);
  clearRun();
  if (!first) return;
  from = data.lobby;
  try {
    scene = new BuildingScene($("scene"), data, carColor, selectFloor);
    new ResizeObserver(layoutScene).observe($("viewport"));
  } catch (error) {
    $("nogl").hidden = false;
    report(`WebGL: ${error.message}`);
  }
  selectFloor(from);
}

function layoutScene() {
  const view = $("viewport");
  scene.resize(view.clientWidth, view.clientHeight, { left: 156, right: 14, top: 34, bottom: 48 });
}

function onState(next) {
  const now = performance.now();
  const silence = (now - stateAt) / 1000;
  if (isLeap(state, next, silence)) motion.leap();
  gap = Math.min(0.2, Math.max(0.03, silence));
  previous = state;
  state = next;
  stateAt = now;
  document.body.classList.toggle("running", next.running);
  setPill(next.waiting ? "busy" : next.link.level, next.link.text);
  syncControls(next);
  updateLinkFromState(next);
  updateFleet(next.cars);
  updateMetrics(next.metrics);
  if (next.message && next.message !== previous?.message) toast(next.message, Math.max(6000, 60 * next.message.length));
  if (next.file && (csvView === "empty" || csvView === "running")) {
    csvView = "running";
    showCsv("running");
    csvRunning(next.file, next.metrics.delivered);
  } else if (!next.file && csvView === "running") {
    setCsvView("empty");
  }
  scene?.setPeople(next.people, next.cars);
}

function syncControls(s) {
  const allocators = { python: "Python twin", host: "Host C++ build", esp32: "ESP32 board" };
  const choices = s.allocators.includes("esp32") ? s.allocators : [...s.allocators, "connect"];
  if ($("allocator").dataset.choices !== choices.join()) {
    $("allocator").dataset.choices = choices.join();
    $("allocator").replaceChildren(...choices.map((v) => new Option(allocators[v] || "ESP32 board…", v)));
  }
  for (const id of ["algorithm", "allocator", "traffic"]) {
    if ($(id).value !== s[id]) $(id).value = s[id];
  }
  $("parking").checked = s.parking;
  $("hold").checked = s.pause_on_decision;
  for (const button of $("speeds").children) button.classList.toggle("on", Number(button.dataset.speed) === s.speed);
}

function setPill(level, message) {
  $("pill").dataset.level = level;
  $("pill").title = message;
  const lines = message.replace(" · ", "\n");       // the way on top, address and round trip below
  if ($("pill-text").textContent !== lines) $("pill-text").textContent = lines;
}

function clearRun() {
  queue.clear();
  emptyBoard();
  scene?.clearPeople();
  $("history").replaceChildren();
  $("activity").replaceChildren();
}

// ------------------------------------------------------------------ animation
function frame() {
  const now = performance.now() / 1000;
  const decision = queue.next(now);
  if (decision) {
    showDecision(decision, hello.cars, queue.skipped);
    scene?.showDecision(decision);
  }
  if (state) {
    $("clock").textContent = fmtClock(state.t);
    $("elapsed").textContent = `t + ${Math.floor(state.t)} s`;
    if (scene) {
      scene.setHour(7 + state.t / 3600);
      const cars = interpolateCars(previous?.cars, state.cars, (performance.now() - stateAt) / 1000 / gap);
      scene.render(calm.matches ? cars : motion.step(cars, Math.min(0.1, now - drawnAt)));
      drawnAt = now;
    }
  }
  requestAnimationFrame(frame);
}

// ------------------------------------------------------------------ call pad
function selectFloor(floor) {
  from = floor;
  $("from").textContent = String(floor);
  scene?.selectFloor(floor);
  $("pad").replaceChildren(...[...hello.floors].reverse().map((dst) => {
    const button = el("button", dst === floor ? "from-floor" : "", String(dst));
    button.type = "button";
    button.disabled = !hello.cars.some((c) => c.floors.includes(floor) && c.floors.includes(dst)) || dst === floor;
    button.addEventListener("click", () => command("call", { src: from, dst }));
    return button;
  }));
}

const stepFloor = (by) => {
  const i = hello.floors.indexOf(from) + by;
  if (i >= 0 && i < hello.floors.length) selectFloor(hello.floors[i]);
};

// ------------------------------------------------------------------ request files
function setCsvView(view) {
  csvView = view;
  showCsv(view);
}

async function preview(body, name) {
  let result;
  try {
    result = await post("/api/csv/preview", body);
  } catch (error) {
    result = { name, error: error.message };
  }
  if (result.error) {
    csvView = "error";
    csvError(result);
  } else {
    previewId = result.id;
    csvView = "preview";
    csvPreview(result);
  }
}

async function readFile(file) {
  if (!file) return;
  if (file.size > 1_000_000) {
    csvView = "error";
    csvError({ name: file.name, error: "The file is larger than 1 MB.", hint: "Split it into smaller files." });
    return;
  }
  await preview({ name: file.name, text: await file.text() }, file.name);
}

async function download() {
  try {
    const blob = await (await request("/api/output.csv")).blob();
    const link = el("a", "");
    link.href = URL.createObjectURL(blob);
    link.download = "output.csv";
    link.click();
    URL.revokeObjectURL(link.href);
  } catch (error) {
    toast(error.message);
  }
}

// ------------------------------------------------------------------ wiring
function wire() {
  $("play").addEventListener("click", () => command(state?.running ? "pause" : "start"));
  $("step").addEventListener("click", () => command("step"));
  $("reset").addEventListener("click", () => command("reset"));
  for (const speed of [1, 4, 10, 20, 40]) {
    const button = el("button", "", `${speed}×`);
    button.type = "button";
    button.dataset.speed = speed;
    button.addEventListener("click", () => command("speed", speed));
    $("speeds").append(button);
  }
  for (const id of ["algorithm", "allocator", "traffic"]) {
    $(id).addEventListener("change", (e) => {
      if (e.target.value === "connect") {
        e.target.value = state.allocator;
        openSheet();
      } else {
        command(id, e.target.value);
      }
      e.target.blur();
    });
  }
  wireConnect(post, toast, (value) => command("allocator", value));
  $("parking").addEventListener("change", (e) => command("parking", e.target.checked));
  $("hold").addEventListener("change", (e) => command("pause_on_decision", e.target.checked));
  $("recenter").addEventListener("click", () => scene?.recenter());
  $("floor-down").addEventListener("click", () => stepFloor(-1));
  $("floor-up").addEventListener("click", () => stepFloor(1));
  for (const tab of document.querySelectorAll("[data-tab]")) {
    tab.addEventListener("click", () => {
      for (const other of document.querySelectorAll("[data-tab]")) other.classList.toggle("on", other === tab);
      for (const panel of document.querySelectorAll("[data-panel]")) panel.hidden = panel.dataset.panel !== tab.dataset.tab;
    });
  }
  for (const button of document.querySelectorAll("[data-sample]")) {
    button.addEventListener("click", () => preview({ sample: button.dataset.sample }, button.textContent));
  }
  $("file").addEventListener("change", (e) => { readFile(e.target.files[0]); e.target.value = ""; });
  $("err-back").addEventListener("click", () => setCsvView("empty"));
  $("pv-cancel").addEventListener("click", () => setCsvView("empty"));
  $("pv-run").addEventListener("click", async () => {
    try {
      await post("/api/csv/run", { id: previewId });
      setCsvView("running");
    } catch (error) {
      toast(error.message);
    }
  });
  $("run-output").addEventListener("click", download);
  $("run-clear").addEventListener("click", () => command("clear"));
  document.addEventListener("keydown", (e) => {
    if (e.code !== "Space" || e.target.closest("button, select, input") || !$("sheet").hidden) return;
    e.preventDefault();
    command(state?.running ? "pause" : "start");
  });
  wireDrop();
}

function wireDrop() {
  const hasFile = (e) => e.dataTransfer?.types.includes("Files");
  addEventListener("dragover", (e) => {
    if (!hasFile(e)) return;
    e.preventDefault();
    $("dropveil").hidden = false;
  });
  addEventListener("dragleave", (e) => { if (!e.relatedTarget) $("dropveil").hidden = true; });
  addEventListener("drop", (e) => {
    e.preventDefault();
    $("dropveil").hidden = true;
    readFile(e.dataTransfer?.files[0]);
  });
}

function report(message) {
  post("/api/clientlog", { message }).catch(() => {});
}

addEventListener("error", (e) => report(`${e.message} (${e.filename}:${e.lineno})`));
addEventListener("unhandledrejection", (e) => report(String(e.reason)));
wire();
listen();
requestAnimationFrame(frame);
