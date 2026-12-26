// The board connection wizard and the "link lost" banner. The server holds the facts (``link`` events);
// this file only picks which step to show. Network names are inserted with textContent only.
import { $, el } from "./panels.js";

const HOTSPOT = "192.168.4.1";
let post, toast, link = null, sim = null, picked = null, confirmed = null, autoScanned = false, autoFound = false;

const send = (op, body = {}) => post("/api/board", { op, ...body }).catch((error) => toast(error.message));
const lockIcon = () => $("lock-icon").content.firstElementChild.cloneNode(true);

const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };

export function openSheet() {
  $("sheet").hidden = false;
  if (link && link.state !== "connected" && !link.boards.length && !link.busy && !autoFound) {
    autoFound = true;
    send("find");
  }
  render();
}

function closeSheet() {
  $("sheet").hidden = true;
  $("cn-pass").value = "";
}

export function updateLink(next) {
  link = next;
  render();
}

export function updateLinkFromState(state) {
  const changed = sim?.down !== state.down || sim?.link.text !== state.link.text || sim?.allocator !== state.allocator;
  sim = state;
  if (!changed) return;
  $("lost").hidden = !state.down;
  render();
}

// Every switch of this computer's Wi-Fi goes through this dialog; nothing else sends confirm.
function ask(title, message, action) {
  text("confirm-title", title);
  text("confirm-text", message);
  confirmed = action;
  $("confirm").hidden = false;
}

function steps(current) {
  [...$("cn-steps").children].forEach((node, i) => {
    node.classList.toggle("done", i < current);
    node.classList.toggle("on", i === current);
  });
}

// 0 reach the board, 1 pick a network, 2 the board joins, 3 move this computer, 4 connected.
function sharedStep() {
  const connected = link.state === "connected";
  if (link.joined) return connected && link.host === link.joined.ip ? 4 : 3;
  if (link.joining) return 2;
  if (!connected) return 0;
  return link.host === HOTSPOT ? 1 : 4;
}

function render() {
  if (!link || $("sheet").hidden) return;
  const connected = link.state === "connected";
  const way = link.way || (connected && link.host !== HOTSPOT ? "shared" : "direct");
  for (const button of document.querySelectorAll("[data-way]")) button.classList.toggle("on", button.dataset.way === way);

  text("cn-status", link.status || "Choose how this computer reaches the board.");
  $("cn-status-row").dataset.level = link.busy ? "busy" : link.level;
  $("cn-cancel").hidden = !link.busy;

  const step = way === "shared" ? sharedStep() : connected ? 4 : 0;
  $("cn-steps").hidden = way !== "shared";
  steps(step);
  $("cn-reach").hidden = step !== 0;
  $("cn-networks").hidden = !(way === "shared" && (step === 1 || step === 2));
  $("cn-move").hidden = !(way === "shared" && step === 3);
  $("cn-done").hidden = step !== 4;
  for (const node of document.querySelectorAll("#sheet button[data-idle]")) node.disabled = link.busy;

  renderReach(way);
  if (!$("cn-networks").hidden) renderNetworks();
  if (link.joined) {
    text("cn-move-title", `The board is on ${link.joined.ssid} at ${link.joined.ip}`);
    text("cn-move-button", `Move this computer to ${link.joined.ssid}`);
    $("cn-move-button").hidden = !link.can_switch;
  }
  if (step === 4) renderDone();
  $("cn-manual").hidden = !link.manual;
  if (link.manual) text("cn-manual-text", `In the Wi-Fi menu, pick ${link.manual}.`);
}

function renderReach(way) {
  text("cn-reach-title", way === "direct"
    ? "Join the board's own Wi-Fi"
    : "First reach the board: right after power-up it is only on its own Wi-Fi");
  text("cn-hotspot", `${link.hotspot.ssid} · password ${link.hotspot.password}`);
  $("cn-join-hotspot").hidden = !link.can_switch;
  const boards = link.boards.map((board, i) => {
    const direct = board.host === HOTSPOT;
    const use = el("button", i === 0 ? "primary" : "", "Connect");
    use.type = "button";
    use.disabled = link.busy;
    use.addEventListener("click", () => send("connect", { host: board.host }));
    return el("li", "", el("span", "", el("b", "", direct ? "Board found · Direct" : "Board found on this network"),
      el("small", "", `${board.host} · ${board.rtt} ms`)), use);
  });
  $("cn-boards").replaceChildren(...boards);
}

function renderNetworks() {
  if (!link.scanned && !link.busy && !autoScanned && link.state === "connected") {
    autoScanned = true;
    send("scan");
  }
  const chosen = link.networks.find((net) => net.ssid === picked);
  $("cn-list").replaceChildren(...link.networks.map((net) => {
    const bars = el("span", "signal", ...[1, 2, 3, 4].map((n) => el("i", n <= net.bars ? "lit" : "")));
    const row = el("button", net.ssid === picked ? "on" : "", el("span", "ssid", net.ssid),
      el("span", "lock", net.joinable ? (net.open ? "Open" : lockIcon()) : "Needs username"), bars);
    row.type = "button";
    row.disabled = !net.joinable || link.busy;
    row.addEventListener("click", () => {
      picked = net.ssid;
      $("cn-pass").value = "";
      render();
      if (!net.open) $("cn-pass").focus();
    });
    return el("li", "", row);
  }));
  text("cn-empty", link.networks.length ? "" : link.scanned ? "The board sees no 2.4 GHz networks." : "Scanning…");
  $("cn-join").hidden = !chosen;
  if (chosen) {
    $("cn-pass").hidden = chosen.open;
    text("cn-join-button", `Connect board to ${chosen.ssid}`);
  }
}

function renderDone() {
  const onHotspot = link.host === HOTSPOT;
  text("cn-done-title", sim?.link.text || `Connected · ${link.host}`);
  text("cn-done-text", sim?.allocator === "esp32"
    ? "The ESP32 decides every call and reports its values."
    : "Python still decides. Handing over to the ESP32 restarts the run.");
  $("cn-decide").hidden = sim?.allocator === "esp32";
  $("cn-leave").hidden = onHotspot;
  $("cn-back").hidden = onHotspot || !link.can_switch;
  text("cn-previous", onHotspot && link.previous
    ? `For internet again, pick ${link.previous} in the Wi-Fi menu (the board link drops).` : "");
}

const hotspotConfirm = () => ask(`Switch this computer to ${link.hotspot.ssid}?`,
  "Internet will drop while this computer is on the board's Wi-Fi.",
  () => send("join_hotspot", { confirm: true }));

export function wireConnect(postJson, showToast, chooseAllocator) {
  post = postJson;
  toast = showToast;
  $("pill").addEventListener("click", openSheet);
  $("sheet-close").addEventListener("click", closeSheet);
  $("sheet").addEventListener("click", (e) => { if (e.target === $("sheet")) closeSheet(); });
  for (const button of document.querySelectorAll("[data-way]")) {
    button.addEventListener("click", () => send("way", { way: button.dataset.way }));
  }
  $("cn-cancel").addEventListener("click", () => send("cancel"));
  $("cn-find").addEventListener("click", () => send("find"));
  $("cn-address-form").addEventListener("submit", (e) => {
    e.preventDefault();
    send("connect", { host: $("cn-address").value });
  });
  $("cn-join-hotspot").addEventListener("click", hotspotConfirm);
  $("cn-back").addEventListener("click", hotspotConfirm);
  $("cn-joined-it").addEventListener("click", () => send("connect", { host: HOTSPOT }));
  for (const id of ["cn-scan", "cn-other"]) $(id).addEventListener("click", () => send("scan"));
  $("cn-join").addEventListener("submit", (e) => {
    e.preventDefault();
    send("join", { ssid: picked, password: $("cn-pass").hidden ? "" : $("cn-pass").value });
    $("cn-pass").value = "";
  });
  $("cn-move-button").addEventListener("click", () => ask(`Switch this computer to ${link.joined.ssid}?`,
    "This computer leaves the board's Wi-Fi (on which there is no internet) and joins that network with the password you just typed.",
    () => send("move_computer", { confirm: true })));
  $("cn-already").addEventListener("click", () => send("connect", { host: link.joined.ip }));
  $("cn-settings").addEventListener("click", () => send("open_settings"));
  $("cn-decide").addEventListener("click", () => { chooseAllocator("esp32"); closeSheet(); });
  $("cn-disconnect").addEventListener("click", () => send("disconnect"));
  $("cn-leave").addEventListener("click", () => send("leave"));
  $("confirm-no").addEventListener("click", () => { $("confirm").hidden = true; });
  $("confirm-yes").addEventListener("click", () => {
    $("confirm").hidden = true;
    confirmed?.();
  });
  $("lost-reconnect").addEventListener("click", () => send("connect", { host: sim.link.host }));
  $("lost-python").addEventListener("click", () => chooseAllocator("python"));
  $("lost-open").addEventListener("click", openSheet);
  addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("confirm").hidden) $("confirm").hidden = true;
    else closeSheet();
  });
}
