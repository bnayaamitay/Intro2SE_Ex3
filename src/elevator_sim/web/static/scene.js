// The 3D building. It only draws what the snapshots say; no simulation logic lives here.
// Each shaft bay is [landing | cabin]: people wait beside the doors, so no floor line ever crosses a cabin.
import * as THREE from "./vendor/three.module.min.js";
import { fmtFloors, passedFloors } from "./viewmodel.js";

const FH = 1, DEPTH = 3.6, FRONT = DEPTH / 2, MAX_PEOPLE = 700, QUEUE_CAP = 8, CABIN_CAP = 8;
const CABIN_D = 1.9, CABIN_Z = 0.45, DOOR_Z = CABIN_Z + CABIN_D / 2, SHAFT_Z = -0.75;
const LOBBY_Z = 0.5, QUEUE_Z = DOOR_Z + 0.12, WAITING = 0.6, RIDING = 0.66;    // people heights, in cabin heights
const PERSON_W = 0.42, FOV = 34, DEG = Math.PI / 180;
const HOME_VIEW = { yaw: -21 * DEG, pitch: 5 * DEG, zoom: 1 };
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function canvasTexture(width, height, draw) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  draw(canvas.getContext("2d"), width, height);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  return texture;
}

function gradient(ctx, x0, y0, x1, y1, ...stops) {
  const g = ctx.createLinearGradient(x0, y0, x1, y1);
  stops.forEach((color, i) => g.addColorStop(i / (stops.length - 1), color));
  return g;
}

// An unlit, exact-colour surface (painted textures, lights).
const painted = (options) => new THREE.MeshBasicMaterial({ toneMapped: false, ...options });

function box(w, h, d, material, x, y, z, parent) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
  mesh.position.set(x, y, z);
  parent.add(mesh);
  return mesh;
}

function plane(w, h, material, x, y, z, parent) {
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), material);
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

function mergeGeometries(parts) {
  const merged = new THREE.BufferGeometry();
  const flat = parts.map((g) => g.toNonIndexed());
  for (const name of ["position", "normal"]) {
    const values = flat.flatMap((g) => Array.from(g.getAttribute(name).array));
    merged.setAttribute(name, new THREE.Float32BufferAttribute(values, 3));
  }
  return merged;
}

// The same shape, blown up a little along its normals.
function inflated(geometry, by) {
  const copy = geometry.clone(), at = copy.getAttribute("position"), normal = copy.getAttribute("normal");
  for (let i = 0; i < at.count; i++) {
    at.setXYZ(i, at.getX(i) + normal.getX(i) * by, at.getY(i) + normal.getY(i) * by, at.getZ(i) + normal.getZ(i) * by);
  }
  return copy;
}

// A label drawn for a fixed size in screen pixels, however far the camera is. ``under`` is a smaller second line.
function labelTexture(text, { color, bg = null, weight = 600, dot = null, extra = "", fill = null, under = "" }) {
  const scale = 3, line = 20, h = under ? 34 : line, font = `${weight} 12px -apple-system, sans-serif`;
  const small = "500 11px -apple-system, sans-serif";
  const probe = document.createElement("canvas").getContext("2d");
  probe.font = font;
  const nameW = probe.measureText(text).width, extraW = extra ? probe.measureText(extra).width + 7 : 0;
  probe.font = small;
  const underW = under ? probe.measureText(under).width : 0, firstW = nameW + extraW + (dot ? 11 : 0);
  const w = Math.ceil(Math.max(firstW, underW) + 14);
  const texture = canvasTexture(w * scale, h * scale, (ctx) => {
    ctx.scale(scale, scale);
    ctx.font = font;
    ctx.textBaseline = "middle";
    if (bg) {
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.roundRect(0.5, 0.5, w - 1, h - 1, 7);
      ctx.fill();
      ctx.strokeStyle = "rgba(255,255,255,.16)";
      ctx.stroke();
    }
    let x = under ? (w - firstW) / 2 : 7;
    if (dot) {
      ctx.fillStyle = dot;
      ctx.beginPath();
      ctx.arc(x + 3, line / 2, 3.5, 0, 2 * Math.PI);
      ctx.fill();
      x += 11;
    }
    ctx.fillStyle = color;
    ctx.fillText(text, x, line / 2 + 0.5);
    if (extra) ctx.fillText(extra, x + nameW + 7, line / 2 + 0.5);
    if (under) {
      ctx.font = small;
      ctx.globalAlpha = 0.86;
      ctx.fillText(under, (w - underW) / 2, line + 5);
      ctx.globalAlpha = 1;
    }
    if (fill !== null) {
      ctx.fillStyle = dot;
      ctx.fillRect(7, h - 3, Math.max(2, (w - 14) * fill), 2);
    }
  });
  texture.userData = { width: w, height: h };
  return texture;
}

export class BuildingScene {
  constructor(canvas, hello, colorFn, onFloor) {
    this.canvas = canvas;
    this.hello = hello;
    this.colorNames = hello.cars.map((_, i) => colorFn(i));
    this.colors = this.colorNames.map((c) => new THREE.Color(c));
    this.onFloor = onFloor;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.2;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(FOV, 1, 1, 3000);
    this.calm = window.matchMedia("(prefers-reduced-motion: reduce)");
    this.people = new Map();
    this.cars = [];
    this.labels = new Set();
    this.floorLabels = [];
    this.pulse = null;
    this.view = { ...HOME_VIEW };
    this.insets = { left: 0, right: 0, top: 0, bottom: 0 };
    this.badgeH = this.floorsPerScale = 0;      // label sizes in floors, known once the camera is placed
    this.clockTime = performance.now();
    this._layout();
    this._environment();
    this._lights();
    this._backdrop();
    this._building();
    this._shafts();
    this._cabins();
    this._crowd();
    this._input();
  }

  // ---------------------------------------------------------------- set-up
  // Proportions follow the building: a wide body, cabins taller than a floor so they stay readable.
  _layout() {
    const n = this.hello.cars.length;
    this.floors = this.hello.floors;
    this.base = this.floors[0];
    this.height = this.floors.length * FH;
    this.cabinH = Math.max(2.05, this.floors.length * 0.075);
    this.unit = this.cabinH / 2.05;
    const target = clamp(2.1 * (this.floors.length + 2), 32, 100);
    this.pitch = clamp((target - 6) / n, 2.3, 8.4 * this.unit);
    this.cabinW = Math.min(4.7 * this.unit, this.pitch * 0.6);
    const gap = Math.min(1.05 * this.unit, this.pitch * 0.15);
    this.landW = this.pitch - this.cabinW - gap - 0.2;
    this.wingW = clamp(target - n * this.pitch, 5, 9);
    const width = this.wingW + n * this.pitch;
    this.left = -width / 2;
    this.right = width / 2;
    this.bayX = (i) => this.left + this.wingW + this.pitch * i;
    this.landX = (i) => this.bayX(i) + 0.12 + this.landW / 2;
    this.shaftX = (i) => this.bayX(i) + this.pitch - this.cabinW / 2 - 0.1;
    this.y = (floor) => (floor - this.base) * FH;
    this.roofY = this.height + Math.max(0.35, this.cabinH - FH + 0.3);
    this.spans = this.hello.cars.map(({ floors }) => ({ lo: this.y(Math.min(...floors)), hi: this.y(Math.max(...floors)) }));
    this.tops = this.spans.map(({ hi }) => this.roofY - (this.height - FH - hi));      // the roof over each shaft
  }

  _environment() {
    const env = new THREE.Scene();
    env.background = new THREE.Color("#1a2440");
    const panel = (color, w, h, x, y, z) => {
      const mesh = plane(w, h, new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide }), x, y, z, env);
      mesh.lookAt(0, 0, 0);
    };
    panel("#ffc794", 9, 3, -8, 2, 4);
    panel("#8fb8ff", 4, 11, 9, 2, 3);
    panel("#ffffff", 11, 2, 0, 9, 2);
    panel("#5a3b58", 20, 6, 0, -6, -6);
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(env, 0.04).texture;
    pmrem.dispose();
  }

  _lights() {
    this.hemi = new THREE.HemisphereLight("#a9bdff", "#2c1f2a", 0.9);
    this.sun = new THREE.DirectionalLight("#ffd2a0", 1.5);
    this.duskColor = new THREE.Color("#ffbd86");
    this.noonColor = new THREE.Color("#fff3e4");
    const h = this.height;
    this.sun.position.set(-h * 0.8, h * 1.1, h * 0.9);
    this.sun.target.position.set(0, h / 2, 0);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.bias = -0.0004;
    this.sun.shadow.normalBias = 0.03;
    this.sun.shadow.radius = 4;
    const span = Math.max(h, this.right - this.left) * 0.8;
    Object.assign(this.sun.shadow.camera, { left: -span, right: span, top: span, bottom: -span, near: 1, far: span * 6 });
    this.scene.add(this.hemi, this.sun, this.sun.target);
  }

  // A far skyline and the ground: depth behind and below the building.
  _backdrop() {
    const width = this.right - this.left, h = this.height;
    const skyline = canvasTexture(2048, 512, (ctx, w, ch) => {
      let seed = 7;
      const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
      for (const [color, top, lit] of [["rgba(56,76,122,.38)", 0.72, 0], ["rgba(20,29,56,.82)", 0.48, 0.07]]) {
        for (let x = 0; x < w;) {
          const bw = 40 + random() * 90, bh = ch * top * (0.3 + random() * 0.7);
          ctx.fillStyle = color;
          ctx.fillRect(x, ch - bh, bw, bh);
          ctx.fillStyle = "rgba(255,196,128,.45)";
          for (let wx = x + 8; wx < x + bw - 10; wx += 14) {
            for (let wy = ch - bh + 10; wy < ch - 8; wy += 18) if (random() < lit) ctx.fillRect(wx, wy, 5, 7);
          }
          x += bw + random() * 26;
        }
      }
      ctx.globalCompositeOperation = "destination-in";
      ctx.fillStyle = gradient(ctx, 0, 0, w, 0, "transparent", "#000", "#000", "#000", "transparent");
      ctx.fillRect(0, 0, w, ch);
    });
    const far = plane(width * 3.4, h * 1.1, painted({ map: skyline, transparent: true, depthWrite: false }),
      0, h * 0.55 - 6, -h * 1.1, this.scene);
    far.renderOrder = -2;

    const pool = canvasTexture(256, 256, (ctx) => {
      const g = ctx.createRadialGradient(128, 128, 8, 128, 128, 128);
      g.addColorStop(0, "rgba(255,190,130,.36)");
      g.addColorStop(0.45, "rgba(110,135,220,.18)");
      g.addColorStop(1, "rgba(110,135,220,0)");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, 256, 256);
    });
    const ground = plane(width * 2.4, DEPTH * 9, painted({ map: pool, transparent: true, depthWrite: false }),
      0, -0.72, 0, this.scene);
    ground.rotation.x = -Math.PI / 2;
    ground.renderOrder = -1;
  }

  _building() {
    const g = new THREE.Group();
    this.scene.add(g);
    const width = this.right - this.left;
    const stone = new THREE.MeshStandardMaterial({ color: "#59678f", roughness: 0.42, metalness: 0.45 });
    const plinth = new THREE.MeshStandardMaterial({ color: "#1b2238", roughness: 0.22, metalness: 0.7 });
    box(width + 0.2, 0.3, DEPTH + 0.1, stone, 0, -0.15, 0, g).receiveShadow = true;
    box(width + 1.8, 0.4, DEPTH + 1.8, plinth, 0, -0.5, 0, g).receiveShadow = true;
    this._roofs(g, stone);
    this._wing(g);
    this._landings(g);
    this._floorLabels(g);
    this.floorGlow = this._marker("#2f95ff");
    this.callGlow = this._marker("#ffffff");
    this.destGlow = this._marker("#ffffff");
  }

  // One roof over the wing and the full-height shafts; a shaft that ends lower gets its own roof down there.
  _roofs(g, stone) {
    const light = painted({ color: "#ffcf9a" });
    const roofs = [{ from: this.left - 0.3, to: this.left + this.wingW, top: this.roofY }];
    this.tops.forEach((top, i) => {
      const last = roofs[roofs.length - 1], to = this.bayX(i) + this.pitch;
      if (Math.abs(last.top - top) < 0.01) last.to = to;
      else roofs.push({ from: this.bayX(i), to, top });
    });
    roofs.forEach((roof, k) => {
      const to = roof.to + (k === roofs.length - 1 ? 0.3 : 0), w = to - roof.from, x = (to + roof.from) / 2;
      box(w, 0.34, DEPTH + 0.5, stone, x, roof.top + 0.17, 0, g).castShadow = true;
      plane(w, 0.05, light, x, roof.top + 0.04, FRONT + 0.26, g);
    });
  }

  // The solid office wing with a painted curtain wall.
  _wing(g) {
    const w = this.wingW, h = this.roofY, x = this.left + w / 2;
    const px = Math.min(72, Math.floor(4096 / h));
    const front = painted({ map: this._facade(w, h, px) });
    const side = painted({ map: this._facade(DEPTH, h, px), color: "#8d97b8" });
    const cap = new THREE.MeshStandardMaterial({ color: "#2a3454", roughness: 0.5, metalness: 0.4 });
    const wing = new THREE.Mesh(new THREE.BoxGeometry(w, h, DEPTH - 0.3), [side, side, cap, cap, front, front]);
    wing.position.set(x, h / 2, -0.15);
    g.add(wing);
    const metal = new THREE.MeshStandardMaterial({ color: "#aab5d0", roughness: 0.25, metalness: 0.9 });
    for (const edge of [this.left, this.left + w]) box(0.12, h, 0.12, metal, edge, h / 2, FRONT - 0.3, g);
  }

  // Windows in a deliberate pattern: a lit lobby, a lit stair core and a warm office band every fifth floor.
  _facade(w, h, px) {
    const bays = Math.max(2, Math.round(w / 1.55));
    return canvasTexture(Math.round(w * px), Math.round(h * px), (ctx, cw, ch) => {
      ctx.fillStyle = gradient(ctx, 0, 0, 0, ch, "#2c3a62", "#232c4a");
      ctx.fillRect(0, 0, cw, ch);
      const bay = cw / bays, core = Math.floor(bays * 0.72);
      this.floors.forEach((floor, f) => {
        const lobby = floor === this.hello.lobby, band = f % 5 === 3;
        for (let k = 0; k < bays; k++) {
          const office = band && k < core;
          const x = k * bay + 2, y = ch - (f + 1) * px + px * 0.1, ww = bay - 4, wh = px * 0.82;
          let glass = ["#2a406c", "#17223f"];
          if (lobby) glass = ["#f4cd9a", "#a9673c"];
          else if (office) glass = [k % 3 ? "#d9a873" : "#eabd85", "#76503f"];
          else if (k === core) glass = ["#8b7a78", "#4b4560"];
          ctx.fillStyle = gradient(ctx, x, y, x, y + wh, ...glass);
          ctx.fillRect(x, y, ww, wh);
          if (!lobby && !office) continue;
          ctx.fillStyle = "rgba(255,246,224,.75)";
          ctx.fillRect(x + ww * 0.18, y + 2, ww * 0.64, 3);
          ctx.fillStyle = "rgba(54,30,26,.38)";
          ctx.fillRect(x + ww * 0.12, y + wh * 0.68, ww * 0.34, wh * 0.32);
        }
      });
      // the dusk sky mirrored in the glass
      ctx.fillStyle = gradient(ctx, 0, ch * 0.05, cw, ch * 0.55,
        "rgba(150,180,255,0)", "rgba(150,180,255,.13)", "rgba(255,170,150,.08)", "rgba(150,180,255,0)");
      ctx.fillRect(0, 0, cw, ch);
    });
  }

  // A ledge and a small lift lobby beside every shaft on the floors that car serves, hung on one slim post.
  // A lobby is dim until somebody waits in it, then it is lit like a cabin.
  _landings(g) {
    const slab = new THREE.MeshStandardMaterial({ color: "#66739d", roughness: 0.45, metalness: 0.45 });
    const post = new THREE.MeshStandardMaterial({ color: "#7c89ab", roughness: 0.3, metalness: 0.9 });
    const lip = painted({ color: "#ffd7a8", transparent: true, opacity: 0.28 });
    const depth = DOOR_Z - LOBBY_Z + 0.05, z = DOOR_Z - depth / 2, places = [];
    this.lobbies = new Map();
    this.hello.cars.forEach((spec, i) => {
      const at = spec.floors.map((f) => this.y(f)), x = this.landX(i), top = this.tops[i];
      instanced(new THREE.BoxGeometry(this.landW, 0.05, depth), slab, at.map((y) => [x, y - 0.025, z]), g)
        .receiveShadow = true;
      instanced(new THREE.BoxGeometry(this.landW, 0.022, 0.014), lip, at.map((y) => [x, y - 0.011, DOOR_Z + 0.005]), g);
      box(0.07, top, 0.07, post, x - this.landW / 2, top / 2, LOBBY_Z, g);
      spec.floors.forEach((floor, k) => {
        this.lobbies.set(`${floor}:${i}`, { index: places.length, light: 0, lit: false });
        places.push([x, at[k] + FH * 0.47, LOBBY_Z]);
      });
    });
    const wall = canvasTexture(128, 64, (ctx, w, h) => {
      ctx.fillStyle = gradient(ctx, 0, 0, 0, h, "#fff3dc", "#edc59a", "#bd9172");
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(w * 0.34, 3, w * 0.32, 3);
    });
    this.lobbyWalls = instanced(new THREE.PlaneGeometry(this.landW, FH * 0.92), painted({ map: wall }), places, g);
    this.lobbyDim = new THREE.Color("#28366b");
    this.lobbyLit = new THREE.Color("#ffffff");
    places.forEach((_, k) => this.lobbyWalls.setColorAt(k, this.lobbyDim));
  }

  _floorLabels(g) {
    this.floors.forEach((floor) => {
      const lobby = floor === this.hello.lobby;
      const label = this._label(String(floor), { color: lobby ? "#ffd9a8" : "#c4cde4" }, [1, 0.5]);
      label.position.set(this.left - 0.25, this.y(floor) + 0.45, FRONT - 0.3);
      g.add(label);
      this.floorLabels.push({ floor, label });
    });
  }

  _label(text, style, center = [0.5, 0.5]) {
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      transparent: true, depthWrite: false, depthTest: false, sizeAttenuation: false, toneMapped: false }));
    sprite.center.set(...center);
    sprite.renderOrder = 3;
    this._setTexture(sprite, labelTexture(text, style));
    this.labels.add(sprite);
    return sprite;
  }

  _setTexture(sprite, texture) {
    sprite.material.map?.dispose();
    sprite.material.map = texture;
    sprite.material.needsUpdate = true;
    this._sizeLabel(sprite);
  }

  _sizeLabel(sprite) {
    if (!this.size) return;
    const perPixel = (2 * Math.tan((FOV * DEG) / 2)) / this.size.height;
    const { width, height } = sprite.material.map.userData;
    sprite.scale.set(width * perPixel, height * perPixel, 1);
  }

  // One highlight per floor: on the wing and on the landings of the cars that stop there, never across a shaft.
  _marker(color) {
    const material = painted({ color, transparent: true, opacity: 0.3, depthWrite: false, blending: THREE.AdditiveBlending });
    const group = new THREE.Group();
    group.userData.material = material;
    plane(this.wingW, FH * 0.84, material, this.left + this.wingW / 2, FH / 2, FRONT - 0.27, group);
    group.userData.landings = this.hello.cars.map((_, i) =>
      plane(this.landW, FH * 0.92, material, this.landX(i), FH * 0.47, LOBBY_Z + 0.02, group));
    group.visible = false;
    this.scene.add(group);
    return group;
  }

  _placeMarker(marker, floor) {
    marker.position.y = this.y(floor);
    marker.userData.landings.forEach((mesh, i) => { mesh.visible = this.hello.cars[i].floors.includes(floor); });
  }

  _shafts() {
    const steel = new THREE.MeshStandardMaterial({ color: "#9aa6c2", roughness: 0.3, metalness: 0.9 });
    this.footing = this._masonry();
    const housing = new THREE.MeshStandardMaterial({ color: "#8b98c4", roughness: 0.55, metalness: 0.25 });
    this.signs = [];
    this.passLabels = [];
    this.hello.cars.forEach((spec, i) => {
      const x = this.shaftX(i), w = this.cabinW + 0.16;
      const lo = this.spans[i].lo, hi = this.spans[i].hi + this.cabinH;
      const tint = this.colorNames[i];
      const back = canvasTexture(128, 16, (ctx) => {
        ctx.fillStyle = "#101731";
        ctx.fillRect(0, 0, 128, 16);
        ctx.fillStyle = gradient(ctx, 0, 0, 128, 0, `${tint}3d`, `${tint}0a`, `${tint}0a`, `${tint}3d`);
        ctx.fillRect(0, 0, 128, 16);
      });
      plane(w, hi - lo, painted({ map: back }), x, (lo + hi) / 2, SHAFT_Z, this.scene);
      for (const side of [-1, 1]) {
        box(0.07, hi - lo, 0.07, steel, x + side * (w / 2), (lo + hi) / 2, SHAFT_Z + 0.06, this.scene);
        box(0.035, hi - lo, 0.035, steel, x + side * this.cabinW * 0.2, (lo + hi) / 2, SHAFT_Z + 0.04, this.scene);
      }
      if (lo > 0) this._ground(i, x, w, lo);
      for (const run of passedFloors(spec.floors, this.floors)) this._passedZone(i, run, x, w - 0.1, tint);
      this._machine(spec, i, x, housing);
    });
  }

  _masonry() {
    return canvasTexture(256, 128, (ctx, w, h) => {
      ctx.fillStyle = "#39456e";
      ctx.fillRect(0, 0, w, h);
      for (let row = 0; row < 4; row++) {
        for (let k = -1; k < 4; k++) {
          ctx.fillStyle = (row * 3 + k * 5) % 4 ? "#4a5785" : "#525f90";
          ctx.fillRect(k * 64 + (row % 2) * 32 + 2, row * 32 + 2, 60, 28);
        }
      }
    });
  }

  // Below the lowest stop there is no shaft: solid masonry up to the first floor served.
  _ground(car, x, w, h) {
    const map = this.footing.clone();
    map.wrapS = map.wrapT = THREE.RepeatWrapping;
    map.repeat.set(w / (3.2 * this.unit), h / (1.6 * this.unit));
    box(w, h, 0.4, painted({ map }), x, h / 2, SHAFT_Z, this.scene);
    const label = this._label("Not served", { color: "#fff", bg: "rgba(9,13,26,.9)" });
    label.position.set(x, h / 2, SHAFT_Z + 0.3);
    label.renderOrder = 2;
    this.scene.add(label);
    this.passLabels.push({ car, label, lo: 0, w, h, upper: false, shown: 1 });
  }

  // Floors the car travels past: no lobby beside them, and a hatched stretch of shaft that says so.
  _passedZone(car, [first, last], x, w, tint) {
    const lo = this.y(first), h = this.y(last) + FH - lo, tile = 0.9 * this.unit;
    const hatch = canvasTexture(64, 64, (ctx) => {
      ctx.fillStyle = "#070b18";
      ctx.fillRect(0, 0, 64, 64);
      ctx.strokeStyle = `${tint}59`;
      ctx.lineWidth = 9;
      for (const d of [-64, 0, 64]) {
        ctx.beginPath();
        ctx.moveTo(d - 8, 72);
        ctx.lineTo(d + 72, -8);
        ctx.stroke();
      }
    });
    hatch.wrapS = hatch.wrapT = THREE.RepeatWrapping;
    hatch.repeat.set(w / tile, h / tile);
    plane(w, h, painted({ map: hatch }), x, lo + h / 2, SHAFT_Z + 0.1, this.scene);
    const edge = painted({ color: tint });
    for (const y of [lo, lo + h]) box(w, 0.05, 0.03, edge, x, y, SHAFT_Z + 0.12, this.scene);
    const name = first === last ? `Floor ${first}` : `Floors ${fmtFloors([first, last], [first, last])}`;
    const label = this._label("No stop", { color: "#fff", bg: "rgba(9,13,26,.9)", under: name });
    label.position.set(x, lo + h / 2, SHAFT_Z + 0.2);
    label.renderOrder = 2;
    this.scene.add(label);
    this.passLabels.push({ car, label, lo, w, h, upper: false, shown: 1 });
  }

  // The hoist on top of the shaft, and a sign with the floors this car serves.
  _machine(spec, i, x, housing) {
    const top = this.tops[i] + 0.34, w = this.cabinW * 0.46, h = 0.42 * this.unit;
    box(w, h, 1.1, housing, x, top + h / 2, CABIN_Z, this.scene).castShadow = true;
    plane(w * 0.7, h * 0.22, painted({ color: this.colorNames[i] }), x, top + h * 0.55, CABIN_Z + 0.56, this.scene);
    const wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.2, 0.12, 20), housing);
    wheel.rotation.x = Math.PI / 2;
    wheel.position.set(x, this.tops[i] - 0.2, CABIN_Z);
    this.scene.add(wheel);
    const floors = fmtFloors(spec.floors, this.floors), style = { color: "#fff", weight: 700, dot: this.colorNames[i] };
    const sign = this._label(spec.id, { ...style, under: `Floors ${floors}` }, [0.5, -0.06]);
    sign.userData.maps = [sign.material.map, labelTexture(spec.id, { ...style, under: floors })];
    sign.position.set(x, top + h, CABIN_Z);
    this.scene.add(sign);
    this.signs.push(sign);
  }

  _cabinMaterials() {
    const metal = (color, roughness) => new THREE.MeshStandardMaterial({ color, roughness, metalness: 0.9 });
    const glass = (color, opacity) => new THREE.MeshStandardMaterial({
      color, roughness: 0.04, metalness: 0.85, transparent: true, opacity, depthWrite: false });
    const interior = canvasTexture(256, 160, (ctx, w, h) => {
      ctx.fillStyle = gradient(ctx, 0, 0, 0, h, "#fff0d4", "#e0ad78", "#8a5a41");
      ctx.fillRect(0, 0, w, h);
      const lamp = ctx.createRadialGradient(w / 2, 0, 4, w / 2, 0, w * 0.62);
      lamp.addColorStop(0, "rgba(255,255,245,.95)");
      lamp.addColorStop(1, "rgba(255,240,200,0)");
      ctx.fillStyle = lamp;
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "rgba(96,58,40,.22)";
      for (const x of [w / 4, w / 2, (w * 3) / 4]) ctx.fillRect(x, 0, 2, h);
      ctx.fillStyle = "rgba(255,255,255,.55)";
      ctx.fillRect(0, h * 0.58, w, 3);
    });
    return {
      frame: metal("#dfe6f5", 0.22), floor: metal("#b9a184", 0.45), roof: metal("#aeb8d2", 0.3),
      side: glass("#b9d4ff", 0.24), door: glass("#cfe4ff", 0.2),
      back: painted({ map: interior }), lamp: painted({ color: "#fff7e4" }),
    };
  }

  _cabins() {
    const materials = this._cabinMaterials();
    const cable = painted({ color: "#66708e" });
    const glowMap = canvasTexture(128, 128, (ctx) => {
      const g = ctx.createRadialGradient(64, 64, 14, 64, 64, 64);
      g.addColorStop(0, "rgba(255,255,255,.9)");
      g.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, 128, 128);
    });
    const spotMap = canvasTexture(256, Math.round((256 * this.cabinH) / this.cabinW), (ctx, w, h) => {
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 5;
      ctx.setLineDash([18, 13]);
      ctx.beginPath();
      ctx.roundRect(5, 5, w - 10, h - 10, 12);
      ctx.stroke();
    });
    this.hello.cars.forEach((spec, i) => {
      const color = this.colors[i], x = this.shaftX(i), w = this.cabinW;
      const group = new THREE.Group();
      group.position.x = x;
      const glow = painted({ map: glowMap, color: color.clone().lerp(new THREE.Color("#ffcf96"), 0.5),
        transparent: true, opacity: 0.45, depthWrite: false, blending: THREE.AdditiveBlending });
      plane(w * 1.45, this.cabinH * 1.8, glow, 0, this.cabinH / 2, SHAFT_Z + 0.12, group);
      this._cabinShell(group, materials, painted({ color }), w);
      const doors = [-1, 1].map((side) => this._door(group, materials, side, w));
      const badge = this._label(spec.id, { color: "#fff" }, [0.5, 0]);
      badge.position.set(0, this.cabinH + 0.2, DOOR_Z);
      group.add(badge);
      this.scene.add(group);

      const rope = new THREE.Mesh(new THREE.BoxGeometry(0.035, 1, 0.035), cable);
      rope.position.set(x, 0, CABIN_Z);
      this.scene.add(rope);
      // where a free car is about to wait: a dashed outline that fades in and out
      const spot = painted({ map: spotMap, color, transparent: true, opacity: 0, depthWrite: false });
      const outline = plane(w, this.cabinH, spot, x, 0, SHAFT_Z + 0.16, this.scene);
      this.cars.push({ group, doors, rope, glow, badge, badgeText: null, w, outline });
    });
  }

  _cabinShell(group, m, accent, w) {
    const h = this.cabinH;
    box(w, 0.1, CABIN_D, m.floor, 0, 0.05, CABIN_Z, group).castShadow = true;
    box(w + 0.08, 0.13, CABIN_D + 0.06, m.roof, 0, h, CABIN_Z, group).castShadow = true;
    box(w * 0.6, 0.02, CABIN_D * 0.6, m.lamp, 0, h - 0.075, CABIN_Z, group);
    plane(w - 0.06, h - 0.1, m.back, 0, h / 2, CABIN_Z - CABIN_D / 2 + 0.03, group);
    for (const side of [-1, 1]) {
      box(0.03, h - 0.1, CABIN_D, m.side, side * (w / 2 - 0.015), h / 2, CABIN_Z, group);
      box(0.06, h, 0.06, m.frame, side * w / 2, h / 2, DOOR_Z, group);
      box(0.05, h, 0.05, m.frame, side * w / 2, h / 2, CABIN_Z - CABIN_D / 2, group);
    }
    box(w + 0.09, 0.11, 0.07, accent, 0, h + 0.01, DOOR_Z + 0.02, group);
    box(w + 0.09, 0.07, 0.07, accent, 0, 0.04, DOOR_Z + 0.02, group);
  }

  // A sliding glass leaf with a metal frame; scaling it on x opens it.
  _door(group, m, side, w) {
    const leaf = new THREE.Group(), lw = w / 2 - 0.04, h = this.cabinH - 0.16;
    box(lw, h, 0.02, m.door, 0, 0, 0, leaf);
    const bar = 0.05 * this.unit;
    for (const s of [-1, 1]) box(bar, h, 0.05, m.frame, s * (lw - bar) / 2, 0, 0, leaf);
    for (const s of [-1, 1]) box(lw, bar, 0.05, m.frame, 0, s * (h - bar) / 2, 0, leaf);
    box(bar * 0.8, h * 0.22, 0.07, m.frame, -side * (lw / 2 - bar * 2.6), -h * 0.04, 0.02, leaf);
    leaf.position.set(side * w / 4, this.cabinH / 2, DOOR_Z - 0.03);
    group.add(leaf);
    return leaf;
  }

  _crowd() {
    const torso = new THREE.LatheGeometry(
      [[0, 0.37], [0.11, 0.38], [0.135, 0.46], [0.165, 0.66], [0.135, 0.745], [0.055, 0.78], [0, 0.785]]
        .map(([r, y]) => new THREE.Vector2(r, y)), 14);
    const head = new THREE.SphereGeometry(0.115, 16, 12);
    head.translate(0, 0.9, 0);
    const leg = new THREE.CapsuleGeometry(0.052, 0.3, 3, 8);
    leg.translate(0, -0.2, 0);
    const material = new THREE.MeshStandardMaterial({ roughness: 0.6, metalness: 0, toneMapped: false });
    const body = mergeGeometries([torso, head]);
    this.bodies = new THREE.InstancedMesh(body, material, MAX_PEOPLE);
    this.legs = new THREE.InstancedMesh(leg, material, MAX_PEOPLE * 2);
    for (const mesh of [this.bodies, this.legs]) {
      mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      mesh.setColorAt(0, new THREE.Color("#ffffff"));
      mesh.castShadow = true;
      mesh.count = 0;
      mesh.frustumCulled = false;
      this.scene.add(mesh);
    }
    // a thin dark rim keeps people readable on a lit wall and on a dark one
    const rim = new THREE.MeshBasicMaterial({ color: "#0b1022", side: THREE.BackSide });
    this.rims = [[this.bodies, body], [this.legs, leg]].map(([people, geometry]) => {
      const mesh = new THREE.InstancedMesh(inflated(geometry, 0.032), rim, people.instanceMatrix.count);
      mesh.instanceMatrix = people.instanceMatrix;
      mesh.frustumCulled = false;
      this.scene.add(mesh);
      return { mesh, people };
    });
    const white = new THREE.Color("#ffffff"), navy = new THREE.Color("#141a30");
    this.bodyColors = this.colors.map((c) => c.clone().lerp(white, 0.1).multiplyScalar(1.7));     // as bright as the car's accent
    this.legColors = this.colors.map((c) => c.clone().lerp(navy, 0.3).multiplyScalar(1.3));
    this.overflow = new Map();
  }

  // ---------------------------------------------------------------- state
  _slots(width, limit) {
    const columns = Math.max(1, Math.floor(width / (PERSON_W * this.unit)));
    return { columns, cap: Math.min(limit, columns * 2), step: width / columns };
  }

  setPeople(people, carStates) {
    const groups = new Map(), seen = new Set(), inside = this.cars.map(() => 0), extra = new Map();
    const ride = this._slots(this.cabinW - 0.3, CABIN_CAP), queue = this._slots(this.landW, QUEUE_CAP);
    for (const lobby of this.lobbies.values()) lobby.lit = false;
    const offset = (k, slots) => ((k % slots.columns) - (slots.columns - 1) / 2) * slots.step;
    for (const p of people) {
      seen.add(p.id);
      let record = this.people.get(p.id);
      if (!record) {
        record = { x: this.landX(p.car) - this.landW / 2, z: QUEUE_Z, floor: p.floor, scale: 0.85, phase: this.people.size };
        this.people.set(p.id, record);
      }
      Object.assign(record, { car: p.car, state: p.state, leaving: false, hidden: false });
      if (p.state === "riding") {
        const k = inside[p.car]++;
        record.hidden = k >= ride.cap;
        record.tx = this.shaftX(p.car) + offset(k, ride);
        record.tz = DOOR_Z - 0.55 - Math.floor(k / ride.columns) * 0.6;
      } else {
        const key = `${p.floor}:${p.car}`;
        const k = groups.get(key) || 0;
        groups.set(key, k + 1);
        record.floor = p.floor;
        record.hidden = k >= queue.cap;
        const row = Math.floor(k / queue.columns);
        record.tx = this.landX(p.car) - offset(k, queue) - (row + 0.7) * queue.step * 0.5;    // the first stands by the doors
        record.tz = QUEUE_Z - row * 0.12;
        const lobby = this.lobbies.get(key);
        if (lobby) lobby.lit = true;
        if (record.hidden) extra.set(key, { floor: p.floor, car: p.car, n: k + 1 - queue.cap });
      }
    }
    for (const [id, record] of this.people) {
      if (!seen.has(id) && !record.leaving) {
        const floor = record.state === "riding" ? Math.round(carStates[record.car].y) : record.floor;
        Object.assign(record, { leaving: true, hidden: false, floor, state: "left", tz: QUEUE_Z,
          tx: this.landX(record.car) - this.landW / 2 });
      }
      const lobby = record.leaving && this.lobbies.get(`${record.floor}:${record.car}`);
      if (lobby) lobby.lit = true;
    }
    this._overflowLabels(extra);
  }

  _overflowLabels(extra) {
    for (const [key, item] of this.overflow) {
      if (extra.get(key)?.n !== item.n) {
        this.scene.remove(item.sprite);
        this.labels.delete(item.sprite);
        item.sprite.material.map.dispose();
        item.sprite.material.dispose();
        this.overflow.delete(key);
      }
    }
    for (const [key, { floor, car, n }] of extra) {
      if (this.overflow.has(key)) continue;
      const sprite = this._label(`+${n}`, { color: "#fff", bg: "rgba(10,14,28,.88)" });
      sprite.position.set(this.landX(car) - this.landW / 2, this.y(floor) + 0.5, FRONT);
      this.scene.add(sprite);
      this.overflow.set(key, { n, sprite });
    }
  }

  clearPeople() {
    this.people.clear();
    for (const lobby of this.lobbies.values()) lobby.lit = false;
    this._overflowLabels(new Map());
    this.pulse = null;
  }

  showDecision(d) {
    const car = this.hello.cars.findIndex((c) => c.id === d.winner);
    if (car < 0) return;
    this.pulse = { car, start: performance.now() };
    for (const [marker, floor] of [[this.callGlow, d.src], [this.destGlow, d.dst]]) {
      marker.userData.material.color.copy(this.colors[car]);
      this._placeMarker(marker, floor);
    }
  }

  selectFloor(floor) {
    this.floorGlow.visible = floor !== null;
    if (floor !== null) this._placeMarker(this.floorGlow, floor);
  }

  setHour(hour) {
    const day = Math.max(0, Math.sin(((hour - 6) / 13) * Math.PI));
    this.sun.intensity = 1.0 + 1.1 * day;
    this.sun.color.copy(this.duskColor).lerp(this.noonColor, day);
    this.hemi.intensity = 0.85 + 0.45 * day;
  }

  // ---------------------------------------------------------------- frame
  render(carStates) {
    const now = performance.now();
    const dt = Math.min(0.1, (now - this.clockTime) / 1000);
    this.clockTime = now;
    const step = this.calm.matches ? 1 : 1 - Math.exp(-dt * 7);
    carStates.forEach((state, i) => this._drawCar(i, state, step));
    this._drawLobbies(step);
    this._drawPassLabels(carStates, step);
    this._drawPeople(carStates, dt, now / 1000);
    this._drawPulse(now);
    this.renderer.render(this.scene, this.camera);
  }

  _drawCar(i, state, step) {
    const car = this.cars[i], y = this.y(state.y);
    car.group.position.y = y;
    car.rope.scale.y = Math.max(0.01, this.tops[i] - y - this.cabinH);
    car.rope.position.y = y + this.cabinH + car.rope.scale.y / 2;
    car.doors.forEach((door, k) => {
      const side = k ? 1 : -1;
      door.scale.x = 1 - 0.86 * state.door;
      door.position.x = side * (car.w / 2 - (car.w / 4) * door.scale.x);
    });
    const parking = state.park !== null && state.park !== undefined;
    if (parking) car.outline.position.y = this.y(state.park) + this.cabinH / 2;
    const spot = car.outline.material;
    spot.opacity += ((parking ? 0.75 : 0) - spot.opacity) * step;
    car.outline.visible = spot.opacity > 0.02;
    const text = state.load ? `${state.load}/${state.cap}` : "";
    if (text !== car.badgeText) {
      car.badgeText = text;
      this._setTexture(car.badge, labelTexture(this.hello.cars[i].id, {
        color: "#fff", bg: "rgba(9,13,26,.86)", weight: 700, dot: this.colorNames[i], extra: text,
        fill: state.load ? Math.min(1, state.load / state.cap) : null }));
    }
  }

  // A shaft label sits in the middle of the longer free stretch above or below the cabin, so the cabin never
  // touches it. It is faded out when the two stretches are equal, which is where it changes sides.
  _drawPassLabels(carStates, step) {
    for (const spot of this.passLabels) {
      const { label, lo, h } = spot, y = this.y(carStates[spot.car].y);
      const foot = clamp(y - 0.3, lo, lo + h), head = clamp(y + this.cabinH + this.badgeH, lo, lo + h);
      const below = foot - lo, above = lo + h - head, room = Math.max(below, above) - label.scale.y * this.floorsPerScale;
      const upper = above > below;
      if (upper !== spot.upper || room < 0) spot.shown = 0;
      else spot.shown += (1 - spot.shown) * step;
      spot.upper = upper;
      label.position.y = upper ? head + above / 2 : lo + below / 2;
      label.material.opacity = Math.min(spot.shown, Math.abs(above - below) / 1.5);
    }
  }

  _drawLobbies(step) {
    const color = new THREE.Color();
    for (const lobby of this.lobbies.values()) {
      const goal = lobby.lit ? 1 : 0;
      if (lobby.light === goal) continue;
      lobby.light = Math.abs(goal - lobby.light) < 0.01 ? goal : lobby.light + (goal - lobby.light) * step;
      this.lobbyWalls.setColorAt(lobby.index, color.lerpColors(this.lobbyDim, this.lobbyLit, lobby.light));
      this.lobbyWalls.instanceColor.needsUpdate = true;
    }
  }

  // Ease a person towards the assigned spot at a walking pace; returns true while walking.
  _walk(p, dt, step) {
    if (this.calm.matches) {
      Object.assign(p, { x: p.tx, z: p.tz, scale: p.leaving ? 0 : 1 });
      return false;
    }
    const dx = p.tx - p.x;
    const pace = Math.max(2.4 * this.unit, Math.abs(dx) * 4.5) * dt;
    p.x += Math.sign(dx) * Math.min(Math.abs(dx), pace);
    p.z += (p.tz - p.z) * step;
    p.scale += ((p.leaving && Math.abs(dx) < 0.2 ? 0 : 1) - p.scale) * step;      // people are never drawn tiny
    return Math.abs(dx) > 0.03;
  }

  _drawPeople(carStates, dt, time) {
    const m = new THREE.Matrix4(), s = new THREE.Vector3(), pos = new THREE.Vector3();
    const q = new THREE.Quaternion(), upright = new THREE.Quaternion(), forward = new THREE.Vector3(0, 0, 1);
    const step = 1 - Math.exp(-dt * 7);
    let n = 0;
    for (const [id, p] of this.people) {
      const walking = this._walk(p, dt, step);
      if (p.leaving && p.scale < 0.8) {
        this.people.delete(id);
        continue;
      }
      if (p.hidden || n >= MAX_PEOPLE) continue;
      if (walking) p.phase += dt * 12;
      const riding = p.state === "riding";
      const size = p.scale * this.cabinH * (riding ? RIDING : WAITING);
      const swing = walking ? Math.sin(p.phase) * 0.6 : 0;
      const idle = p.state === "waiting" && !this.calm.matches ? Math.sin(time * 1.7 + p.phase) * 0.012 : 0;
      const ground = riding ? this.y(carStates[p.car].y) + 0.1 : this.y(p.floor);
      if (p.riding !== undefined && p.riding !== riding) p.drop = p.ground + p.drop - ground;  // step over, no cut
      p.drop = this.calm.matches ? 0 : (p.drop || 0) * Math.exp(-dt * 9);
      Object.assign(p, { riding, ground });
      const floorY = ground + p.drop;
      const bob = walking ? Math.abs(Math.cos(p.phase)) * 0.045 : idle;
      this.bodies.setMatrixAt(n, m.compose(pos.set(p.x, floorY + bob * size, p.z), upright, s.setScalar(size)));
      this.bodies.setColorAt(n, this.bodyColors[p.car]);
      for (const k of [0, 1]) {
        const side = k ? 1 : -1;
        q.setFromAxisAngle(forward, swing * side);
        pos.set(p.x + side * 0.065 * size, floorY + (0.4 + bob) * size, p.z);
        this.legs.setMatrixAt(n * 2 + k, m.compose(pos, q, s));
        this.legs.setColorAt(n * 2 + k, this.legColors[p.car]);
      }
      n++;
    }
    this.bodies.count = n;
    this.legs.count = n * 2;
    for (const { mesh, people } of this.rims) mesh.count = people.count;
    for (const mesh of [this.bodies, this.legs]) {
      mesh.instanceMatrix.needsUpdate = true;
      mesh.instanceColor.needsUpdate = true;
    }
  }

  // The winner of the latest decision glows, with its call and destination floors.
  _drawPulse(now) {
    const age = this.pulse ? (now - this.pulse.start) / 2200 : 1;
    let fade = 0;
    if (age < 1) fade = this.calm.matches ? 0.7 : Math.min(1, age * 8) * (1 - age);
    this.cars.forEach((car, i) => {
      car.glow.opacity = 0.42 + (this.pulse?.car === i ? fade * 0.58 : 0);
    });
    this.callGlow.visible = this.destGlow.visible = fade > 0;
    this.callGlow.userData.material.opacity = fade * 0.4;
    this.destGlow.userData.material.opacity = fade * 0.22;
  }

  // ---------------------------------------------------------------- camera
  resize(width, height, insets) {
    this.size = { width, height };
    this.insets = insets;
    this.renderer.setSize(width, height, false);
    this.labels.forEach((sprite) => this._sizeLabel(sprite));
    this.fit();
  }

  // Aim at the middle of the building and pick the distance so it fills the free area between the overlays.
  fit() {
    if (!this.size) return;
    const { width, height } = this.size, { left, right, top, bottom } = this.insets;
    const freeW = Math.max(100, width - left - right), freeH = Math.max(100, height - top - bottom);
    const { yaw, pitch, zoom } = this.view;
    const target = new THREE.Vector3(0, this.roofY / 2, 0);
    const dir = new THREE.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch));
    const cam = this.camera;
    cam.aspect = width / height;
    cam.clearViewOffset();
    const corners = [], outline = [[this.left - 1.3, this.roofY], [this.left + this.wingW, this.roofY],
      ...this.tops.map((y, i) => [this.bayX(i) + this.pitch + 0.4, y])];
    for (const [x, roof] of outline)
      for (const y of [-0.7, roof + 0.6]) for (const z of [-FRONT, FRONT]) corners.push(new THREE.Vector3(x, y, z));
    let distance = this.height * 3, bounds;
    const measure = () => {
      cam.position.copy(target).addScaledVector(dir, distance);
      cam.lookAt(target);
      cam.updateProjectionMatrix();
      cam.updateMatrixWorld();
      const pts = corners.map((c) => c.clone().project(cam));
      const xs = pts.map((p) => (p.x + 1) * width / 2), ys = pts.map((p) => (1 - p.y) * height / 2);
      bounds = { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
    };
    for (let pass = 0; pass < 4; pass++) {
      measure();
      distance *= Math.max((bounds.x1 - bounds.x0) / freeW, (bounds.y1 - bounds.y0) / freeH);
    }
    distance /= zoom;
    measure();
    const dx = (bounds.x0 + bounds.x1) / 2 - (left + freeW / 2), dy = (bounds.y0 + bounds.y1) / 2 - (top + freeH / 2);
    cam.setViewOffset(width, height, dx, dy, width, height);
    cam.updateProjectionMatrix();
    this._thinLabels((bounds.y1 - bounds.y0) / (this.roofY + 1.3));
    this._fitSigns();
  }

  // Signs drop the word "Floors", then disappear, when there is no room; the elevator list has the same facts.
  _fitSigns() {
    const { width, height } = this.size, at = new THREE.Vector3();
    const size = (sprite) => sprite.material.map.userData;
    const xs = this.signs.map((sign) => at.copy(sign.position).project(this.camera).x * width / 2);
    const fits = (k) => this.signs.every((sign, i) => i === 0 || xs[i] - xs[i - 1]
      > (sign.userData.maps[k].userData.width + this.signs[i - 1].userData.maps[k].userData.width) / 2);
    const choice = [0, 1].find(fits);
    this.signs.forEach((sign) => {
      sign.visible = choice !== undefined;
      sign.material.map = sign.userData.maps[choice ?? 1];
      this._sizeLabel(sign);
    });
    const distance = this.camera.position.distanceTo(at.set(0, this.roofY / 2, 0));
    const perUnit = height / (2 * Math.tan((FOV * DEG) / 2) * distance);
    this.badgeH = 26 / perUnit;
    this.floorsPerScale = distance;          // a label's scale is its size at distance 1
    for (const { label, w, h } of this.passLabels) {
      label.visible = 1.4 * w * perUnit * Math.cos(this.view.yaw) > size(label).width && h * perUnit > size(label).height;
    }
  }

  // Show every floor number only while they do not collide.
  _thinLabels(pixelsPerFloor) {
    const every = [1, 2, 5, 10, 20].find((n) => n * pixelsPerFloor >= 13) || 50;
    for (const { floor, label } of this.floorLabels) {
      label.visible = floor === this.hello.lobby
        || (floor % every === 0 && Math.abs(floor - this.hello.lobby) * pixelsPerFloor >= 13);
    }
  }

  recenter() {
    this.view = { ...HOME_VIEW };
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
      this.view.yaw = clamp(drag.yaw - dx * 0.005, -55 * DEG, 55 * DEG);
      this.view.pitch = clamp(drag.pitch + dy * 0.004, 0, 40 * DEG);
      this.fit();
    });
    c.addEventListener("pointerup", (e) => {
      if (drag && !drag.moved) this._pick(e);
      drag = null;
    });
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.view.zoom = clamp(this.view.zoom * Math.exp(-e.deltaY * 0.0015), 0.6, 3);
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
    if (!hit || hit.x < this.left - 1.3 || hit.x > this.right + 0.5) return;
    const i = Math.floor(hit.y / FH);
    if (i >= 0 && i < this.floors.length) this.onFloor(this.floors[i]);
  }
}
