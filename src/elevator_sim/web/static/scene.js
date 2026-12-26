// The 3D building. It only draws what the snapshots say; no simulation logic lives here.
import * as THREE from "./vendor/three.module.min.js";

const FH = 1, DEPTH = 2.6, FRONT = DEPTH / 2, CABIN_H = 0.84, MAX_PEOPLE = 700, QUEUE_CAP = 8, CABIN_CAP = 6;
const DEG = Math.PI / 180;

function textSprite(text, { size = 44, color = "#cdd5e6", weight = 600, bg = null, height = 0.42 } = {}) {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  const font = `${weight} ${size}px -apple-system, sans-serif`;
  ctx.font = font;
  canvas.width = Math.ceil(ctx.measureText(text).width) + 28;
  canvas.height = size + 20;
  ctx.font = font;
  if (bg) {
    ctx.fillStyle = bg;
    ctx.beginPath();
    ctx.roundRect(0, 0, canvas.width, canvas.height, canvas.height / 2);
    ctx.fill();
  }
  ctx.fillStyle = color;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, canvas.width / 2, canvas.height / 2 + 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false }));
  sprite.scale.set(height * canvas.width / canvas.height, height, 1);
  return sprite;
}

function box(w, h, d, material, x, y, z, parent) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
  mesh.position.set(x, y, z);
  parent.add(mesh);
  return mesh;
}

function instanced(geometry, material, positions, parent) {
  const mesh = new THREE.InstancedMesh(geometry, material, positions.length);
  const m = new THREE.Matrix4();
  positions.forEach((p, i) => mesh.setMatrixAt(i, m.makeTranslation(p[0], p[1], p[2])));
  parent.add(mesh);
  return mesh;
}

export class BuildingScene {
  constructor(canvas, hello, colorFn, onFloor) {
    this.canvas = canvas;
    this.hello = hello;
    this.colors = hello.cars.map((_, i) => new THREE.Color(colorFn(i)));
    this.onFloor = onFloor;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.35;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(22, 1, 1, 2000);
    this.people = new Map();
    this.cars = [];
    this.selected = null;
    this.pulse = null;
    this.view = { yaw: -27 * DEG, pitch: 3.5 * DEG, zoom: 1 };
    this.insets = { left: 0, right: 0, top: 0, bottom: 0 };
    this.clockTime = performance.now();
    this._layout();
    this._environment();
    this._lights();
    this._building();
    this._cabins();
    this._crowd();
    this._input();
  }

  // ---------------------------------------------------------------- set-up
  _layout() {
    const n = this.hello.cars.length;
    this.floors = this.hello.floors;
    this.base = this.floors[0];
    this.pitch = n <= 6 ? 3.2 : n <= 10 ? 2.4 : 1.7;
    this.cabinW = this.pitch - 0.7;
    this.lobbyW = n <= 6 ? 9 : 7;
    const shafts = n * this.pitch;
    this.left = -(this.lobbyW + shafts) / 2;
    this.right = -this.left;
    this.shaftX = (i) => this.left + this.lobbyW + this.pitch * (i + 0.5);
    this.y = (floor) => (floor - this.base) * FH;
    this.height = this.floors.length * FH;
  }

  _environment() {
    const env = new THREE.Scene();
    env.background = new THREE.Color("#1a2236");
    const panel = (color, w, h, x, y, z) => {
      const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide }));
      mesh.position.set(x, y, z);
      mesh.lookAt(0, 0, 0);
      env.add(mesh);
    };
    panel("#ffd2a6", 8, 3, -8, 3, 4);
    panel("#9cc4ff", 4, 10, 9, 2, 3);
    panel("#ffffff", 10, 2, 0, 9, 2);
    panel("#4a3550", 20, 6, 0, -6, -6);
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(env, 0.04).texture;
    pmrem.dispose();
  }

  _lights() {
    this.hemi = new THREE.HemisphereLight("#b7c8ff", "#2a1f2c", 0.7);
    this.sun = new THREE.DirectionalLight("#ffd9b0", 1.7);
    const h = this.height;
    this.sun.position.set(-h * 0.7, h * 1.2, h * 0.9);
    this.sun.target.position.set(0, h / 2, 0);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.bias = -0.0004;
    this.sun.shadow.normalBias = 0.03;
    const span = Math.max(h, this.right - this.left);
    Object.assign(this.sun.shadow.camera, { left: -span, right: span, top: span, bottom: -span, near: 1, far: span * 5 });
    this.scene.add(this.hemi, this.sun, this.sun.target);
  }

  _building() {
    const g = new THREE.Group();
    this.scene.add(g);
    const width = this.right - this.left + 0.3;
    const slab = new THREE.MeshStandardMaterial({ color: "#69759a", roughness: 0.55, metalness: 0.3 });
    const edge = new THREE.MeshBasicMaterial({ color: "#b4c6f0", transparent: true, opacity: 0.55 });
    const levels = Array.from({ length: this.floors.length + 1 }, (_, i) => i * FH);
    // full floors in the lobby; in front of the shafts only a ledge for the queue, so the cars stay visible
    const ledge = FRONT - 0.95, shaftsW = this.right - this.left - this.lobbyW + 0.15;
    const lobbyW = width - shaftsW;
    for (const [w, d, x, z] of [[lobbyW, DEPTH, -width / 2 + lobbyW / 2, 0],
      [shaftsW, ledge, width / 2 - shaftsW / 2, FRONT - ledge / 2]]) {
      const slabs = instanced(new THREE.BoxGeometry(w, 0.07, d), slab, levels.map((y) => [x, y - 0.035, z]), g);
      slabs.receiveShadow = slabs.castShadow = true;
    }
    instanced(new THREE.BoxGeometry(width, 0.014, 0.014), edge, levels.map((y) => [0, y - 0.01, FRONT]), g);

    // back wall with windows: a few are lit, as at dusk
    const wall = new THREE.MeshStandardMaterial({ color: "#36415f", roughness: 0.85, metalness: 0.1 });
    box(this.lobbyW + 0.15, this.height, 0.08, wall, this.left + this.lobbyW / 2, this.height / 2, -FRONT, g).receiveShadow = true;
    const panes = [], lit = [];
    const columns = Math.floor((this.lobbyW - 0.5) / 1.05);
    this.floors.forEach((_, f) => {
      for (let k = 0; k < columns; k++) {
        const p = [this.left + 0.75 + k * 1.05, f * FH + 0.52, -FRONT + 0.06];
        ((f * 7 + k * 13) % 11 < 2 ? lit : panes).push(p);
      }
    });
    const pane = new THREE.PlaneGeometry(0.8, 0.56);
    instanced(pane, new THREE.MeshStandardMaterial({ color: "#2b3d68", roughness: 0.15, metalness: 0.7 }), panes, g);
    instanced(pane, new THREE.MeshBasicMaterial({ color: "#c99a68", transparent: true, opacity: 0.55 }), lit, g);

    const metal = new THREE.MeshStandardMaterial({ color: "#8994ad", roughness: 0.35, metalness: 0.85 });
    const posts = [this.left - 0.08, this.right + 0.08];
    for (let i = 0; i <= this.hello.cars.length; i++) posts.push(this.left + this.lobbyW + i * this.pitch);
    posts.forEach((x, k) => {
      box(0.05, this.height, 0.05, metal, x, this.height / 2, -FRONT + 0.05, g);
      if (k !== 2 && (k < 2 || k === posts.length - 1)) box(0.07, this.height, 0.07, metal, x, this.height / 2, FRONT - 0.05, g);
    });
    box(width + 0.3, 0.2, DEPTH + 0.3, slab, 0, this.height + 0.1, 0, g).castShadow = true;
    const plinth = new THREE.MeshStandardMaterial({ color: "#222a3f", roughness: 0.5, metalness: 0.4 });
    box(width + 1.4, 0.4, DEPTH + 1.4, plinth, 0, -0.27, 0, g).receiveShadow = true;

    // soft pool of light on the ground
    const c = document.createElement("canvas");
    c.width = c.height = 256;
    const ctx = c.getContext("2d");
    const grad = ctx.createRadialGradient(128, 128, 10, 128, 128, 128);
    grad.addColorStop(0, "rgba(110,140,220,.28)");
    grad.addColorStop(1, "rgba(110,140,220,0)");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 256, 256);
    const pool = new THREE.Mesh(new THREE.PlaneGeometry(width * 2.2, DEPTH * 6),
      new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false }));
    pool.rotation.x = -Math.PI / 2;
    pool.position.y = -0.48;
    g.add(pool);

    const every = this.floors.length > 40 ? 5 : 1;
    this.floors.forEach((floor, i) => {
      if (i % every) return;
      const label = textSprite(floor === this.hello.lobby ? "L" : String(floor),
        { color: floor === this.hello.lobby ? "#ffd9a8" : "#d5ddf0", height: 0.82 });
      label.position.set(this.left - 0.75, this.y(floor) + 0.45, FRONT);
      g.add(label);
    });

    this.floorGlow = this._marker("#0a84ff", 0.16);
    this.callGlow = this._marker("#ffffff", 0);
    this.destGlow = this._marker("#ffffff", 0);
  }

  _marker(color, opacity) {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(this.right - this.left, FH - 0.09, 0.02),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false }));
    mesh.position.set(0, FH / 2, -FRONT + 0.1);
    mesh.visible = false;
    this.scene.add(mesh);
    return mesh;
  }

  _cabins() {
    const steel = new THREE.MeshStandardMaterial({ color: "#c3cbdc", roughness: 0.28, metalness: 0.9 });
    const cable = new THREE.MeshBasicMaterial({ color: "#59627a" });
    this.hello.cars.forEach((spec, i) => {
      const color = this.colors[i], x = this.shaftX(i), w = this.cabinW;
      const lo = Math.min(...spec.floors), hi = Math.max(...spec.floors);
      const glass = new THREE.MeshStandardMaterial({ color, roughness: 0.05, metalness: 0.4,
        transparent: true, opacity: 0.11, depthWrite: false, emissive: color, emissiveIntensity: 0.12 });
      const shaftH = this.y(hi) - this.y(lo) + FH;
      box(this.pitch - 0.14, shaftH, 1.62, glass, x, this.y(lo) + shaftH / 2, -0.12, this.scene);
      const blocked = this.floors.filter((f) => f > lo && f < hi && !spec.floors.includes(f));
      if (blocked.length) {
        instanced(new THREE.BoxGeometry(this.pitch - 0.2, FH - 0.12, 0.03),
          new THREE.MeshBasicMaterial({ color: "#0b0f1b", transparent: true, opacity: 0.55 }),
          blocked.map((f) => [x, this.y(f) + FH / 2, -FRONT + 0.14]), this.scene);
      }

      const group = new THREE.Group();
      group.position.x = x;
      const shell = new THREE.MeshStandardMaterial({ color: "#aab4ca", roughness: 0.4, metalness: 0.75 });
      const warm = new THREE.MeshStandardMaterial({ color: "#8a6a48", emissive: color.clone().lerp(new THREE.Color("#ffd39c"), 0.45), emissiveIntensity: 0.95,
        roughness: 0.7 });
      const accent = new THREE.MeshBasicMaterial({ color });
      box(w, 0.05, 1.3, shell, 0, 0.025, -0.1, group).castShadow = true;
      box(w, 0.08, 1.3, shell, 0, CABIN_H, -0.1, group).castShadow = true;
      box(w, CABIN_H, 0.04, warm, 0, CABIN_H / 2, -0.73, group);
      box(0.035, CABIN_H, 1.3, shell, -w / 2, CABIN_H / 2, -0.1, group);
      box(0.035, CABIN_H, 1.3, shell, w / 2, CABIN_H / 2, -0.1, group);
      box(w + 0.1, 0.09, 0.05, accent, 0, CABIN_H + 0.01, 0.58, group);
      box(w + 0.1, 0.07, 0.05, accent, 0, 0.035, 0.58, group);
      for (const side of [-1, 1]) box(0.07, CABIN_H, 0.05, accent, side * (w / 2 + 0.015), CABIN_H / 2, 0.58, group);
      const door = new THREE.MeshStandardMaterial({ color: color.clone().lerp(new THREE.Color("#ffffff"), 0.55), roughness: 0.22,
        metalness: 0.6, emissive: color, emissiveIntensity: 0.22, transparent: true, opacity: 0.5 });
      const doors = [-1, 1].map((side) => box(w / 2 - 0.015, CABIN_H - 0.09, 0.025, door, side * w / 4, CABIN_H / 2, 0.55, group));
      this.scene.add(group);

      const rope = new THREE.Mesh(new THREE.BoxGeometry(0.02, 1, 0.02), cable);
      rope.position.set(x, 0, -0.1);
      this.scene.add(rope);
      box(this.pitch * 0.55, 0.22, 0.5, steel, x, this.height + 0.31, 0, this.scene);
      const name = textSprite(spec.id, { color: "#0b1020", bg: `#${color.getHexString()}`, weight: 700, height: 1.0 });
      name.position.set(x, this.height + 1.1, 0.3);
      this.scene.add(name);
      this.cars.push({ group, doors, rope, glass, x, w, badge: null, badgeText: "" });
    });
  }

  _crowd() {
    const material = () => new THREE.MeshStandardMaterial({ color: "#ffffff", roughness: 0.55, metalness: 0.05,
      emissive: "#3a3a3a" });
    this.bodies = new THREE.InstancedMesh(new THREE.CapsuleGeometry(0.135, 0.22, 4, 10), material(), MAX_PEOPLE);
    this.heads = new THREE.InstancedMesh(new THREE.SphereGeometry(0.11, 14, 10), material(), MAX_PEOPLE);
    for (const mesh of [this.bodies, this.heads]) {
      mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      mesh.setColorAt(0, new THREE.Color("#ffffff"));
      mesh.castShadow = true;
      mesh.count = 0;
      mesh.frustumCulled = false;
      this.scene.add(mesh);
    }
    this.overflow = new Map();
  }

  // ---------------------------------------------------------------- state
  setPeople(people, carStates) {
    const groups = new Map(), seen = new Set(), inside = this.cars.map(() => 0), extra = new Map();
    for (const p of people) {
      seen.add(p.id);
      let record = this.people.get(p.id);
      if (!record) {
        record = { x: this.left + 0.3, z: 0.95, floor: p.floor, scale: 0 };
        this.people.set(p.id, record);
      }
      Object.assign(record, { car: p.car, state: p.state, leaving: false, hidden: false });
      const car = this.cars[p.car];
      if (p.state === "riding") {
        const k = inside[p.car]++;
        record.hidden = k >= CABIN_CAP;
        record.tx = car.x + ((k % 3) - 1) * car.w * 0.29;
        record.tz = -0.12 - Math.floor(k / 3) * 0.3;
      } else {
        const key = `${p.floor}:${p.car}`;
        const k = groups.get(key) || 0;
        groups.set(key, k + 1);
        record.floor = p.floor;
        record.hidden = k >= QUEUE_CAP;
        record.tx = car.x + ((k % 4) - 1.5) * Math.min(0.46, car.w * 0.24);
        record.tz = 1.16 - Math.floor(k / 4) * 0.2;
        if (record.hidden) extra.set(key, { floor: p.floor, car: p.car, n: k + 1 - QUEUE_CAP });
      }
    }
    for (const [id, record] of this.people) {
      if (!seen.has(id) && !record.leaving) {
        const f = record.floor;
        Object.assign(record, { leaving: true, hidden: false, tx: this.left + 0.2, tz: 1.0, state: "left",
          floor: record.state === "riding" ? Math.round(carStates[record.car].y) : f });
      }
    }
    this._overflowLabels(extra);
  }

  _overflowLabels(extra) {
    for (const [key, item] of this.overflow) {
      if (extra.get(key)?.n !== item.n) {
        this.scene.remove(item.sprite);
        this.overflow.delete(key);
      }
    }
    for (const [key, { floor, car, n }] of extra) {
      if (this.overflow.has(key)) continue;
      const sprite = textSprite(`+${n}`, { bg: "rgba(10,14,28,.85)", color: "#fff", height: 0.34 });
      sprite.position.set(this.cars[car].x + this.cars[car].w / 2, this.y(floor) + 0.55, FRONT);
      this.scene.add(sprite);
      this.overflow.set(key, { n, sprite });
    }
  }

  clearPeople() {
    this.people.clear();
    this._overflowLabels(new Map());
    this.pulse = null;
  }

  showDecision(d) {
    const car = this.hello.cars.findIndex((c) => c.id === d.winner);
    if (car < 0) return;
    this.pulse = { car, start: performance.now() };
    for (const [mesh, floor] of [[this.callGlow, d.src], [this.destGlow, d.dst]]) {
      mesh.material.color.copy(this.colors[car]);
      mesh.position.y = this.y(floor) + FH / 2;
    }
  }

  selectFloor(floor) {
    this.selected = floor;
    this.floorGlow.visible = floor !== null;
    if (floor !== null) this.floorGlow.position.y = this.y(floor) + FH / 2;
  }

  setHour(hour) {
    const day = Math.max(0, Math.sin(((hour - 6) / 13) * Math.PI));
    this.sun.intensity = 1.1 + 1.2 * day;
    this.sun.color.set("#ffc08a").lerp(new THREE.Color("#fff4e6"), day);
    this.hemi.intensity = 0.95 + 0.45 * day;
  }

  // ---------------------------------------------------------------- frame
  render(carStates) {
    const now = performance.now();
    const dt = Math.min(0.1, (now - this.clockTime) / 1000);
    this.clockTime = now;
    carStates.forEach((state, i) => this._drawCar(this.cars[i], state));
    this._drawPeople(carStates, dt);
    this._drawPulse(now);
    this.renderer.render(this.scene, this.camera);
  }

  _drawCar(car, state) {
    const y = this.y(state.y);
    car.group.position.y = y;
    const top = this.height;
    car.rope.scale.y = Math.max(0.01, top - y - CABIN_H);
    car.rope.position.y = y + CABIN_H + car.rope.scale.y / 2;
    car.doors.forEach((door, k) => {
      const side = k ? 1 : -1, open = state.door;
      door.scale.x = 1 - 0.88 * open;
      door.position.x = side * (car.w / 2 - (car.w / 4) * door.scale.x);
    });
    const text = state.load ? `${state.load}/${state.cap}` : "";
    if (text !== car.badgeText) {
      if (car.badge) car.group.remove(car.badge);
      car.badge = text ? textSprite(text, { bg: "rgba(10,14,28,.82)", color: "#fff", height: 0.5 }) : null;
      if (car.badge) {
        car.badge.position.set(0, CABIN_H + 0.3, 0.75);
        car.badge.material.depthTest = false;
        car.badge.renderOrder = 2;
        car.group.add(car.badge);
      }
      car.badgeText = text;
    }
  }

  _drawPeople(carStates, dt) {
    const m = new THREE.Matrix4(), s = new THREE.Vector3(), pos = new THREE.Vector3(), q = new THREE.Quaternion();
    const step = 1 - Math.exp(-dt * 7);
    let n = 0;
    for (const [id, p] of this.people) {
      p.x += (p.tx - p.x) * step;
      p.z += (p.tz - p.z) * step;
      p.scale += ((p.leaving ? 0 : 1) - p.scale) * (p.leaving ? step * 0.45 : step);
      if (p.leaving && p.scale < 0.08) {
        this.people.delete(id);
        continue;
      }
      if (p.hidden || n >= MAX_PEOPLE) continue;
      const floorY = p.state === "riding" ? this.y(carStates[p.car].y) + 0.05 : this.y(p.floor);
      s.setScalar(p.scale);
      this.bodies.setMatrixAt(n, m.compose(pos.set(p.x, floorY + 0.25 * p.scale, p.z), q, s));
      this.heads.setMatrixAt(n, m.compose(pos.set(p.x, floorY + 0.62 * p.scale, p.z), q, s));
      this.bodies.setColorAt(n, this.colors[p.car]);
      this.heads.setColorAt(n, this.colors[p.car]);
      n++;
    }
    for (const mesh of [this.bodies, this.heads]) {
      mesh.count = n;
      mesh.instanceMatrix.needsUpdate = true;
      mesh.instanceColor.needsUpdate = true;
    }
  }

  _drawPulse(now) {
    const age = this.pulse ? (now - this.pulse.start) / 2200 : 1;
    const fade = age < 1 ? Math.min(1, age * 8) * (1 - age) : 0;
    this.cars.forEach((car, i) => {
      const hit = this.pulse && this.pulse.car === i ? fade : 0;
      car.glass.emissiveIntensity = 0.12 + hit * 0.9;
      car.glass.opacity = 0.11 + hit * 0.2;
    });
    this.callGlow.visible = this.destGlow.visible = fade > 0;
    this.callGlow.material.opacity = fade * 0.4;
    this.destGlow.material.opacity = fade * 0.18;
  }

  // ---------------------------------------------------------------- camera
  resize(width, height, insets) {
    this.size = { width, height };
    this.insets = insets;
    this.renderer.setSize(width, height, false);
    this.fit();
  }

  // Aim at the middle of the building and pick the distance so it fills the free area between the overlays.
  fit() {
    if (!this.size) return;
    const { width, height } = this.size, { left, right, top, bottom } = this.insets;
    const freeW = Math.max(100, width - left - right), freeH = Math.max(100, height - top - bottom);
    const { yaw, pitch, zoom } = this.view;
    const target = new THREE.Vector3(0, this.height / 2 + 0.35, 0);
    const dir = new THREE.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch));
    const cam = this.camera;
    cam.aspect = width / height;
    cam.clearViewOffset();
    const corners = [];
    for (const x of [this.left - 1.1, this.right + 0.5])
      for (const y of [-0.45, this.height + 1.6]) for (const z of [-FRONT, FRONT]) corners.push(new THREE.Vector3(x, y, z));
    let distance = this.height * 3, box2;
    for (let pass = 0; pass < 3; pass++) {
      cam.position.copy(target).addScaledVector(dir, distance);
      cam.lookAt(target);
      cam.updateProjectionMatrix();
      cam.updateMatrixWorld();
      const pts = corners.map((c) => c.clone().project(cam));
      const xs = pts.map((p) => (p.x + 1) * width / 2), ys = pts.map((p) => (1 - p.y) * height / 2);
      box2 = { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
      distance *= Math.max((box2.x1 - box2.x0) / freeW, (box2.y1 - box2.y0) / freeH);
    }
    distance /= zoom;
    cam.position.copy(target).addScaledVector(dir, distance);
    cam.lookAt(target);
    const dx = (box2.x0 + box2.x1) / 2 - (left + freeW / 2), dy = (box2.y0 + box2.y1) / 2 - (top + freeH / 2);
    cam.setViewOffset(width, height, dx, dy, width, height);
    cam.updateProjectionMatrix();
    cam.updateMatrixWorld();
  }

  recenter() {
    this.view = { yaw: -27 * DEG, pitch: 3.5 * DEG, zoom: 1 };
    this.fit();
  }

  _input() {
    let drag = null;
    const c = this.canvas;
    c.addEventListener("pointerdown", (e) => {
      drag = { x: e.clientX, y: e.clientY, yaw: this.view.yaw, pitch: this.view.pitch, moved: false };
      c.setPointerCapture(e.pointerId);
    });
    c.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.moved ||= Math.hypot(dx, dy) > 4;
      if (!drag.moved) return;
      this.view.yaw = Math.max(-70 * DEG, Math.min(70 * DEG, drag.yaw - dx * 0.005));
      this.view.pitch = Math.max(0, Math.min(45 * DEG, drag.pitch + dy * 0.004));
      this.fit();
    });
    c.addEventListener("pointerup", (e) => {
      if (drag && !drag.moved) this._pick(e);
      drag = null;
    });
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.view.zoom = Math.max(0.6, Math.min(3, this.view.zoom * Math.exp(-e.deltaY * 0.0015)));
      this.fit();
    }, { passive: false });
    c.addEventListener("dblclick", () => this.recenter());
  }

  _pick(event) {
    const rect = this.canvas.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1), this.camera);
    const hit = ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 0, 1), -FRONT), new THREE.Vector3());
    if (!hit || hit.x < this.left - 1 || hit.x > this.right + 0.5) return;
    const i = Math.floor(hit.y / FH);
    if (i >= 0 && i < this.floors.length) this.onFloor(this.floors[i]);
  }
}
