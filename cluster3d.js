// The living picture at the top of the overview. Every column is a node: its height is the CPU in use
// and the lights above it are its GPUs. Streams of light are running jobs, the swarm around the core
// is jobs that wait. dashboards.js decides what is shown; without WebGL the picture stays hidden.
// The core and the signals are in core3d.js.
import * as THREE from "./vendor/three/three.module.min.js";
import { Core, CORE } from "./core3d.js";
import { FULL_VERTEX, Glow, HEAD, instanced, LIGHT, onOtherScreen, Pace, POINT_FRAGMENT, points, random, shade, SKY_FRAGMENT } from "./scene-kit.js";

const STEP = 1.5; // from one cell of the floor to the next
const ROW = STEP * 0.8660254; // from one row of cells to the next
const TALL = 3; // height of a column at 100%
const MOST_STREAMS = 160;
const MOST_WAITING = 240;
const MOST_NAMES = 60;

const { motion } = Charts;
const host = document.querySelector("#clusterScene");
const shared = { time: { value: 0 }, pixels: { value: 800 }, screen: { value: new THREE.Vector2(1, 1) }, load: { value: 0 }, away: { value: 14 } };

let renderer = null;
let scene = null;
let camera = null;
let glow = null;
let parts = {};
let items = [];
let places = [];
let levels = [];
let names = [];
let rooms = []; // the width that every name takes on the screen
let line = 15; // and its height
let streams = [];
let rings = [];
let load = 0;
let picked = -1;
let covered = []; // where the heading and the buttons are, no name is written there
let frame = 0;
let last = 0;
let clock = 0;
let step = 0; // seconds since the last picture
let visible = false;
let pace = null;
const view = { yaw: 0, tilt: 0.5, far: 14, near: 1.5, wide: 4 };
const drag = { on: false, moved: 0, x: 0, y: 0 };

// --- shaders -------------------------------------------------------------------

const COLUMN_VERTEX = `
  attribute vec2 place;
  attribute vec3 tint;
  attribute float level;
  attribute float phase;
  attribute float alarm;
  uniform float side;
  uniform float shell;
  varying vec3 vTint;
  varying vec3 vNormal;
  varying vec3 vView;
  varying vec2 vUv;
  varying float vHeight;
  varying float vTop;
  varying float vCap;
  varying float vPhase;
  varying float vAlarm;
  varying float vFar;
  void main() {
    float tall = mix(level, ${TALL.toFixed(2)} + 0.25, shell);
    vec3 spot = vec3(position.x + place.x, position.y * tall * side, position.z + place.y);
    vTint = tint;
    vUv = uv;
    vHeight = position.y * tall;
    vTop = tall;
    vCap = step(0.5, normal.y);
    vPhase = phase;
    vAlarm = alarm;
    vNormal = vec3(normal.x, normal.y * side, normal.z);
    vView = cameraPosition - spot;
    vec4 seen = viewMatrix * vec4(spot, 1.0);
    vFar = -seen.z;
    gl_Position = projectionMatrix * seen;
  }
`;

const COLUMN_FRAGMENT = `
  ${HEAD}
  uniform float side;
  uniform float shell;
  uniform float away;
  varying vec3 vTint;
  varying vec3 vNormal;
  varying vec3 vView;
  varying vec2 vUv;
  varying float vHeight;
  varying float vTop;
  varying float vCap;
  varying float vPhase;
  varying float vAlarm;
  varying float vFar;
  float hexagon(vec2 p) {
    p = abs(p);
    return max(p.y * 1.1547, p.y * 0.5774 + p.x);
  }
  void main() {
    float high = clamp(vHeight, 0.0, vTop); // at the rim of a wall seen from the side the raw value runs away and flashes
    float rim = pow(max(1.0 - abs(dot(normalize(vNormal), normalize(vView))), 0.0), 2.0);
    float edge = smoothstep(0.88, 1.0, abs(fract(vUv.x * 6.0) - 0.5) * 2.0);
    float part = high / vTop;
    float light;
    if (vCap > 0.5) {
      float d = hexagon((vUv - 0.5) * 2.0);
      float wave = fract(time * 0.32 + vPhase);
      light = 0.20 + 1.5 * smoothstep(0.82, 0.96, d) + 0.9 * (1.0 - wave) * smoothstep(0.14, 0.0, abs(d - wave));
    } else {
      float rise = fract(high * 0.5 - time * (0.16 + 0.12 * vTop / ${TALL.toFixed(2)}) + vPhase);
      float band = smoothstep(0.0, 0.05, rise) * smoothstep(0.42, 0.05, rise);
      float slots = smoothstep(0.10, 0.22, fract(high * 6.0)) * smoothstep(0.02, 0.09, abs(fract(vUv.x * 6.0) - 0.5) + 0.0);
      light = 0.05 + 0.20 * part * part + edge * (0.28 + 0.9 * part) + band * slots * 0.55 + rim * 0.2;
      light += 1.6 * smoothstep(vTop - 0.07, vTop, high) + 0.55 * smoothstep(0.05, 0.0, high);
    }
    if (shell > 0.5) light = vCap > 0.5 ? 0.22 * smoothstep(0.86, 0.98, hexagon((vUv - 0.5) * 2.0)) : edge * 0.085 + rim * 0.02;
    light *= 1.0 + vAlarm * (0.05 + 0.5 * sin(time * 3.4 + vPhase * 6.0));
    float haze = exp(-max(vFar / away - 0.7, 0.0) * 0.6);
    vec3 color = vTint * light + vec3(0.75, 0.9, 1.0) * pow(max(light, 0.0), 3.0) * 0.022;
    if (side < 0.0) color *= vCap > 0.5 ? 0.0 : 0.13 * exp(-high * 2.4);
    gl_FragColor = vec4(color * haze, 1.0);
  }
`;

// The cell of the floor a column stands on.
const PAD_VERTEX = `
  attribute vec2 place;
  attribute vec3 tint;
  attribute float alarm;
  varying vec3 vTint;
  varying vec2 vSpot;
  varying float vAlarm;
  varying float vFar;
  void main() {
    vTint = tint;
    vSpot = position.xz;
    vAlarm = alarm;
    vec4 seen = viewMatrix * vec4(position.x + place.x, 0.0, position.z + place.y, 1.0);
    vFar = -seen.z;
    gl_Position = projectionMatrix * seen;
  }
`;

const PAD_FRAGMENT = `
  ${HEAD}
  uniform float away;
  varying vec3 vTint;
  varying vec2 vSpot;
  varying float vAlarm;
  varying float vFar;
  void main() {
    vec2 q = abs(vSpot);
    float d = max(q.x, q.x * 0.5 + q.y * 0.8660254) / ${(STEP / 2).toFixed(3)};
    float wide = fwidth(d) * 1.3 + 0.02;
    float light = 0.06 + 0.30 * exp(-max(d - 0.69, 0.0) * 9.0) + 0.55 * smoothstep(1.0 - wide * 2.0, 1.0 - wide, d);
    light *= 1.0 + vAlarm * 0.5 * sin(time * 3.4);
    gl_FragColor = vec4(vTint * light * exp(-max(vFar / away - 0.7, 0.0) * 0.6), 1.0);
  }
`;

const BEACON_VERTEX = `
  attribute vec2 place;
  attribute vec3 tint;
  attribute float alarm;
  varying vec3 vTint;
  varying float vPart;
  varying float vSoft;
  void main() {
    vTint = tint * alarm;
    vPart = position.y;
    float wide = 0.45 + position.y * 0.5;
    vec3 spot = vec3(position.x * wide + place.x, position.y * 7.0, position.z * wide + place.y);
    vSoft = dot(normalize(position.xz), normalize(cameraPosition.xz - place));
    gl_Position = projectionMatrix * viewMatrix * vec4(spot, alarm > 0.0 ? 1.0 : 0.0);
  }
`;

const BEACON_FRAGMENT = `
  ${HEAD}
  varying vec3 vTint;
  varying float vPart;
  varying float vSoft;
  void main() {
    float beat = 0.6 + 0.4 * sin(time * 3.4 - vPart * 5.0);
    gl_FragColor = vec4(vTint * pow(max(1.0 - vPart, 0.0), 2.2) * 0.62 * beat * pow(abs(vSoft), 2.5), 1.0);
  }
`;

const GPU_VERTEX = `
  ${HEAD}
  uniform float pixels;
  attribute vec3 tint;
  attribute vec3 seat;
  attribute float lit;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float turn = seat.z + time * 0.55;
    vec3 spot = vec3(seat.x + cos(turn) * 0.52, position.y + 0.42 + 0.07 * sin(time * 1.6 + seat.z * 3.0), seat.y + sin(turn) * 0.52);
    vec4 seen = viewMatrix * vec4(spot, 1.0);
    vTint = tint;
    vLight = mix(0.16, 1.35, lit);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * mix(0.13, 0.25, lit) / -seen.z;
  }
`;

const SWARM_VERTEX = `
  ${HEAD}
  uniform float pixels;
  attribute vec4 seed;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float turn = seed.x * 6.2832 + time * (0.25 + seed.y * 0.35);
    float reach = 1.35 + seed.z * 0.75;
    vec3 spot = vec3(cos(turn) * reach, ${CORE.toFixed(2)} + (seed.w - 0.5) * 1.1 + 0.16 * sin(time * 1.2 + seed.x * 40.0), sin(turn) * reach);
    vec4 seen = viewMatrix * vec4(spot, 1.0);
    vTint = vec3(1.0, 0.50, 0.05);
    vLight = 0.7 + 0.5 * sin(time * 2.0 + seed.y * 30.0);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * (0.11 + seed.w * 0.07) / -seen.z;
  }
`;

const DUST_VERTEX = `
  ${HEAD}
  uniform float pixels;
  attribute vec4 seed;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float up = fract(seed.y + time * (0.012 + seed.w * 0.02));
    vec3 spot = vec3((seed.x - 0.5) * 34.0 + sin(time * 0.2 + seed.w * 20.0) * 0.6, up * 8.0, (seed.z - 0.5) * 22.0);
    vec4 seen = viewMatrix * vec4(spot, 1.0);
    vTint = mix(vec3(0.10, 0.55, 0.95), vec3(0.20, 0.40, 1.0), seed.w);
    vLight = 0.5 * sin(up * 3.1416);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * (0.03 + seed.w * 0.05) / -seen.z;
  }
`;

const FLOOR_VERTEX = `
  varying vec2 vSpot;
  void main() {
    vSpot = position.xz;
    gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0);
  }
`;

const FLOOR_FRAGMENT = `
  ${HEAD}
  uniform float reach;
  varying vec2 vSpot;
  void main() {
    vec2 grid = vec2(1.0, 1.7320508);
    vec2 p = vSpot / ${STEP.toFixed(2)} + grid * 0.5;
    vec4 cell = floor(vec4(p, p - grid * 0.5) / grid.xyxy) + 0.5;
    vec4 off = vec4(p - cell.xy * grid, p - (cell.zw + 0.5) * grid);
    vec2 q = abs(dot(off.xy, off.xy) < dot(off.zw, off.zw) ? off.xy : off.zw);
    float d = max(dot(q, grid * 0.5), q.x);
    float wide = fwidth(d) * 1.3 + 0.006;
    float line = smoothstep(0.5 - wide, 0.5, d);
    float far = length(vSpot * vec2(0.62, 1.0));
    float wave = fract(time * 0.11) * (reach + 7.0);
    float later = fract(time * 0.11 + 0.5) * (reach + 7.0);
    float pulse = exp(-abs(far - wave) * 2.2) * exp(-wave * 0.12) + exp(-abs(far - later) * 2.2) * exp(-later * 0.12);
    float fall = exp(-far * far / (reach * reach * 1.7));
    vec3 color = mix(vec3(0.03, 0.42, 0.90), vec3(0.02, 0.18, 0.70), smoothstep(0.0, reach, far));
    float light = line * (0.24 + 1.7 * pulse) * fall + pulse * 0.07 * fall + 0.32 * exp(-far * 1.1);
    gl_FragColor = vec4(color * light, 1.0);
  }
`;

// --- building -----------------------------------------------------------------

function material(vertexShader, fragmentShader, uniforms = {}, options = {}) {
  return new THREE.ShaderMaterial({ vertexShader, fragmentShader, uniforms: { ...shared, ...uniforms }, ...options });
}

function add(geometry, look, order = 0, kind = THREE.Mesh) {
  const thing = new kind(geometry, look);
  thing.frustumCulled = false;
  thing.renderOrder = order;
  scene.add(thing);
  return thing;
}

function build() {
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(36, 1, 0.3, 400);

  parts.sky = add(new THREE.PlaneGeometry(2, 2), material(FULL_VERTEX, SKY_FRAGMENT, { yaw: { value: 0 } }, { depthTest: false, depthWrite: false }), -10);

  const floor = new THREE.PlaneGeometry(240, 200).rotateX(-Math.PI / 2);
  parts.floor = add(floor, material(FLOOR_VERTEX, FLOOR_FRAGMENT, { reach: { value: 6 } }, LIGHT), 2);

  const shape = new THREE.CylinderGeometry(0.6, 0.6, 1, 6, 1, false).translate(0, 0.5, 0);
  parts.columns = new THREE.InstancedBufferGeometry();
  parts.columns.index = shape.index;
  ["position", "normal", "uv"].forEach((name) => parts.columns.setAttribute(name, shape.attributes[name]));
  add(parts.columns, material(COLUMN_VERTEX, COLUMN_FRAGMENT, { side: { value: -1 }, shell: { value: 0 } }, { ...LIGHT, side: THREE.BackSide }), 1);
  add(parts.columns, material(COLUMN_VERTEX, COLUMN_FRAGMENT, { side: { value: 1 }, shell: { value: 0 } }), 0);
  add(parts.columns, material(COLUMN_VERTEX, COLUMN_FRAGMENT, { side: { value: 1 }, shell: { value: 1 } }, LIGHT), 4);

  const cell = new THREE.CircleGeometry(STEP / Math.sqrt(3), 6, Math.PI / 2).rotateX(-Math.PI / 2);
  parts.pads = new THREE.InstancedBufferGeometry();
  parts.pads.index = cell.index;
  parts.pads.setAttribute("position", cell.attributes.position);
  add(parts.pads, material(PAD_VERTEX, PAD_FRAGMENT, {}, LIGHT), 3);

  const cone = new THREE.CylinderGeometry(1, 1, 1, 24, 1, true).translate(0, 0.5, 0);
  parts.beacons = new THREE.InstancedBufferGeometry();
  parts.beacons.index = cone.index;
  parts.beacons.setAttribute("position", cone.attributes.position);
  add(parts.beacons, material(BEACON_VERTEX, BEACON_FRAGMENT, {}, { ...LIGHT, side: THREE.DoubleSide }), 5);

  parts.core = new Core(add, material);

  parts.gpus = add(points({}, 1), material(GPU_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.swarm = add(points({ seed: random(MOST_WAITING, 4) }, MOST_WAITING), material(SWARM_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.swarm.geometry.setDrawRange(0, 0);
  add(points({ seed: random(420, 4) }, 420), material(DUST_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
}

// --- what is shown --------------------------------------------------------------

// [along the row, row] of up to five columns, on cells in front of the core.
const FEW = [[], [[0, 2]], [[-1, 2], [1, 2]], [[-2, 2], [0, 2], [2, 2]], [[-2.5, 1], [-1, 2], [1, 2], [2.5, 1]], [[-3.5, 1], [-2, 2], [0, 2], [2, 2], [3.5, 1]]];

// Cells of a honeycomb around the core, wider than deep, filled from left to right.
function arrange(count) {
  if (FEW[count]) return FEW[count].map(([along, row]) => ({ x: STEP * along, z: ROW * row }));
  const reach = Math.ceil(Math.sqrt(count) * 1.6) + 5;
  const cells = [];
  for (let row = -reach; row <= reach; row += 1) {
    for (let column = -reach; column <= reach; column += 1) {
      const x = STEP * (column + (Math.abs(row) % 2) / 2);
      const z = ROW * row;
      if (Math.hypot(x / 1.2, z) >= 2.05) cells.push({ x, z, far: Math.hypot(x / 2.6, z) });
    }
  }
  return cells.sort((a, b) => a.far - b.far || a.x - b.x || a.z - b.z).slice(0, count).sort((a, b) => a.x - b.x || a.z - b.z);
}

const wanted = (item) => (item.off ? 0.16 : 0.2 + Math.min(Math.max(item.value || 0, 0), 1) * (TALL - 0.2));

function rebuild() {
  const old = new Map(names.map((name, index) => [name, levels[index]]));
  names = items.map((item) => item.name);
  places = arrange(items.length);
  levels = items.map((item) => old.get(item.name) ?? 0.02);
  [parts.columns, parts.pads, parts.beacons].forEach((geometry) => {
    geometry.setAttribute("place", instanced(places.flatMap(({ x, z }) => [x, z]), 2));
    geometry.instanceCount = items.length;
  });
  parts.columns.setAttribute("level", instanced(levels, 1));
  parts.columns.setAttribute("phase", instanced(items.map((_, index) => (index * 0.618) % 1), 1));
  view.wide = Math.max(...places.map(({ x }) => Math.abs(x)), 3) + 1;
  view.near = Math.max(...places.map(({ z }) => Math.abs(z)), 2) + 0.8;
  parts.floor.material.uniforms.reach.value = Math.max(view.near * 1.5, view.wide * 0.8, 6);
  const labels = document.querySelector("#clusterSceneNames");
  labels.replaceChildren(...(items.length <= MOST_NAMES ? items : []).map(() => document.createElement("span")));
}

// Writes the names. Returns whether one of them was another one before.
function letter(texts) {
  const labels = [...document.querySelector("#clusterSceneNames").children];
  return labels.filter((label, index) => {
    if (label.textContent === texts[index]) return false;
    label.textContent = texts[index];
    return true;
  }).length > 0;
}

// Three.js remembers how many copies the first drawing had. Without dispose() a new node or job would stay invisible.
function paint() {
  [parts.columns, parts.pads, parts.beacons].forEach((geometry) => geometry.dispose());
  const tint = instanced(items.flatMap((item) => shade(item.color)), 3);
  const alarm = instanced(items.map((item) => Number(!!item.alarm)), 1);
  [parts.columns, parts.pads, parts.beacons].forEach((geometry) => {
    geometry.setAttribute("tint", tint);
    geometry.setAttribute("alarm", alarm);
  });
  const seats = [];
  items.forEach((item, owner) => {
    const count = Math.min(item.lights || 0, 16);
    for (let index = 0; index < count; index += 1) seats.push({ owner, turn: (index / count) * Math.PI * 2, lit: index < Math.round(((item.lit || 0) / item.lights) * count) });
  });
  parts.gpus.owners = seats.map((seat) => seat.owner);
  const lamp = shade("#ff6a24");
  parts.gpus.geometry.dispose();
  parts.gpus.geometry = points({
    seat: new THREE.Float32BufferAttribute(seats.flatMap(({ owner, turn }) => [places[owner].x, places[owner].z, turn]), 3),
    tint: new THREE.Float32BufferAttribute(seats.flatMap(() => lamp), 3),
    lit: new THREE.Float32BufferAttribute(seats.map((seat) => Number(seat.lit)), 1)
  }, seats.length);

  parts.core.connect(streams.map(({ to, color, seed, out, back }) => {
    const { name, value } = items[to];
    return { key: `${name} ${seed}`, to, color, seed, ...places[to], out: out ?? value, back: back ?? value };
  }), rings);
  raise(1, true);
}

// Moves the columns towards their height, and whatever sits on top of them.
function raise(part, always = false) {
  let moved = always;
  items.forEach((item, index) => {
    const gap = wanted(item) - levels[index];
    if (Math.abs(gap) < 0.002) return;
    levels[index] += gap * (always ? 0 : part);
    moved = true;
  });
  if (!moved) return;
  const level = parts.columns.attributes.level;
  level.array.set(levels);
  level.needsUpdate = true;
  const seats = parts.gpus.geometry.attributes.position;
  parts.gpus.owners.forEach((owner, index) => seats.setY(index, levels[owner]));
  seats.needsUpdate = true;
  parts.core.lift((stream) => levels[stream.to]);
}

function aim() {
  const yaw = view.yaw + (motion.paused ? 0 : Math.sin(clock * 0.13) * 0.3);
  const across = Math.tan((camera.fov * Math.PI) / 360) * camera.aspect;
  const [ahead, aside] = [Math.abs(Math.cos(yaw)), Math.abs(Math.sin(yaw))];
  const wide = view.wide * ahead + view.near * aside;
  const deep = view.near * ahead + view.wide * aside;
  const far = Math.max(wide / across + deep * 0.8, (deep + 5) * 1.28, 11);
  view.far += (far - view.far) * (running() ? 1 - Math.exp(-step * 3.5) : 1);
  shared.away.value = view.far;
  camera.position.set(Math.sin(yaw) * Math.cos(view.tilt) * view.far, 1.1 + Math.sin(view.tilt) * view.far, Math.cos(yaw) * Math.cos(view.tilt) * view.far);
  camera.lookAt(0, 0.4, 0);
  camera.updateMatrixWorld();
  parts.sky.material.uniforms.yaw.value = yaw;
  parts.core.turn(yaw, shared.pixels.value / view.far);
}

const spot = new THREE.Vector3();
function name() {
  const labels = document.querySelector("#clusterSceneNames").children;
  if (!labels.length) return;
  const { clientWidth, clientHeight } = host;
  const spots = [];
  const middle = near.set(0, CORE, 0).distanceTo(camera.position);
  const heart = near.project(camera).clone();
  const wide = (shared.pixels.value / renderer.getPixelRatio()) * 1.1 / middle;
  for (let index = 0; index < labels.length; index += 1) {
    spot.set(places[index].x, levels[index] + (items[index].lights ? 0.8 : 0.38), places[index].z);
    const away = spot.distanceTo(camera.position);
    spot.project(camera);
    spots.push({ index, away: picked === index ? 0 : away, x: ((spot.x + 1) / 2) * clientWidth, y: ((1 - spot.y) / 2) * clientHeight });
  }
  // The nearest names win where several would lie on top of each other.
  const shown = [];
  spots.sort((a, b) => a.away - b.away).forEach(({ index, away, x, y }) => {
    const label = labels[index];
    const hidden = away > middle && Math.hypot(x - ((heart.x + 1) / 2) * clientWidth, y - ((1 - heart.y) / 2) * clientHeight) < wide;
    const half = Math.max(rooms[index] / 2 - 5, 17); // Two names may share the empty space around them.
    const under = covered.some((box) => x + half > box.left && x - half < box.right && y < box.bottom);
    const free = !hidden && !under && shown.every((other) => Math.abs(other.x - x) > other.half + half || Math.abs(other.y - y) > line);
    if (free) shown.push({ x, y, half });
    label.style.opacity = free ? 0.92 : 0;
    label.style.transform = `translate(-50%, -100%) translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    label.classList.toggle("picked", picked === index);
  });
}

const OVER = [".hero-title", ".hero-actions", ".wall-clock"].map((part) => document.querySelector(`#clusterHero ${part}`));

function cover() {
  const box = host.getBoundingClientRect();
  covered = OVER.map((part) => part.getBoundingClientRect()).filter(({ width }) => width).map(({ left, right, bottom }) => (
    { left: left - box.left, right: right - box.left, bottom: bottom - box.top + 5 + line })); // A name stands above its point.
}

function measureNames() {
  const labels = [...document.querySelector("#clusterSceneNames").children];
  rooms = labels.map((label) => label.offsetWidth);
  if (labels.length) line = (Number.parseFloat(getComputedStyle(labels[0]).fontSize) / 11) * 15; // They are larger on a wall.
}

function render() {
  shared.time.value = clock;
  aim();
  pace.draw(() => glow.render(scene, camera));
  name();
}

function resize() {
  if (!renderer || !host.clientWidth) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 1.75) * pace.quality;
  renderer.setPixelRatio(ratio);
  renderer.setSize(host.clientWidth, host.clientHeight);
  const width = Math.round(host.clientWidth * ratio);
  const height = Math.round(host.clientHeight * ratio);
  glow.resize(width, height);
  camera.aspect = host.clientWidth / host.clientHeight;
  camera.fov = camera.aspect < 1.2 ? 48 : 36;
  camera.updateProjectionMatrix();
  shared.screen.value.set(width, height);
  shared.pixels.value = height / Math.tan((camera.fov * Math.PI) / 360) / 2;
  glow.final.uniforms.edge.value.set(width, document.body.classList.contains("wall") ? 0 : height, 4 * ratio, ratio); // On a wall there is no frame.
  if (!running()) render();
}

const running = () => visible && !motion.paused && !pace.weak && !document.hidden && items.length > 0;

function tick(now) {
  frame = 0;
  if (!running()) return;
  frame = requestAnimationFrame(tick);
  const gap = now - last;
  if (gap < pace.gap) return;
  last = now;
  const seconds = Math.min(gap / 1000, 0.1);
  clock += seconds;
  step = seconds;
  const part = 1 - Math.exp(-seconds * 2.6);
  raise(part);
  shared.load.value += (load - shared.load.value) * part;
  parts.core.move(seconds, shared.load.value, part);
  render();
  if (!pace.slower(gap)) return;
  if (pace.weak) wake();
  else resize();
}

// Shows the final state without movement.
function settle() {
  if (!renderer || !items.length || !host.clientWidth) return;
  levels = items.map(wanted);
  raise(1, true);
  shared.load.value = load;
  parts.core.move(0, load, 1);
  render();
}

function wake() {
  const button = document.querySelector("#scenePause");
  button.textContent = motion.paused || pace.weak ? t("움직임 시작") : t("움직임 멈춤"); // What the next press does.
  button.hidden = pace.software && !motion.paused; // Without a graphics card this picture never moves.
  const note = document.querySelector("#sceneNote");
  note.textContent = motion.paused ? "" : pace.excuse;
  note.hidden = !note.textContent;
  if (running() && !frame) {
    last = performance.now();
    pace.rest();
    frame = requestAnimationFrame(tick);
  } else if (!running() && visible) settle();
}

// --- pointer ----------------------------------------------------------------------

const ray = new THREE.Raycaster();
const foot = new THREE.Vector3();
const head = new THREE.Vector3();
const near = new THREE.Vector3();

// A name stands above its column, in front of everything else.
const nameAt = ({ clientX, clientY }) => [...document.querySelector("#clusterSceneNames").children].findIndex((label) => {
  const { left, right, top, bottom } = label.getBoundingClientRect();
  return label.style.opacity !== "0" && clientX > left && clientX < right && clientY > top && clientY < bottom;
});

function find(event) {
  const named = nameAt(event);
  if (named >= 0) return named;
  const box = host.getBoundingClientRect();
  ray.setFromCamera(new THREE.Vector2(((event.clientX - box.left) / box.width) * 2 - 1, 1 - ((event.clientY - box.top) / box.height) * 2), camera);
  let best = -1;
  let nearest = Infinity;
  places.forEach(({ x, z }, index) => {
    foot.set(x, 0, z);
    head.set(x, Math.max(levels[index], 0.5), z);
    if (ray.ray.distanceSqToSegment(foot, head, near) > 0.32) return;
    const away = near.distanceTo(camera.position);
    if (away < nearest) [best, nearest] = [index, away];
  });
  return best;
}

function bindPointer() {
  host.addEventListener("pointerdown", (event) => {
    Object.assign(drag, { on: event.pointerType !== "touch", moved: 0, x: event.clientX, y: event.clientY });
    if (drag.on) host.setPointerCapture(event.pointerId);
  });
  host.addEventListener("pointermove", (event) => {
    const [x, y] = [event.clientX - drag.x, event.clientY - drag.y];
    drag.moved += Math.abs(x) + Math.abs(y); // A finger that slides over the picture does not mean to open a server either.
    Object.assign(drag, { x: event.clientX, y: event.clientY });
    if (drag.on) {
      view.yaw -= x * 0.006;
      view.tilt = Math.min(Math.max(view.tilt + y * 0.004, 0.2), 1.2);
      if (!running()) render();
    }
    picked = drag.on && drag.moved > 6 ? -1 : find(event);
    host.style.cursor = drag.on ? "grabbing" : picked >= 0 && items[picked].open ? "pointer" : "grab";
    if (picked >= 0) Charts.showTip(event.clientX, event.clientY, items[picked].title || items[picked].name, items[picked].rows);
    else Charts.hideTip();
  });
  host.addEventListener("pointerup", (event) => {
    drag.on = false;
    const index = find(event);
    const box = host.getBoundingClientRect();
    if (drag.moved <= 6 && index >= 0) items[index].open?.({ x: event.clientX - box.left, y: event.clientY - box.top });
  });
  host.addEventListener("dblclick", () => {
    Object.assign(view, { yaw: 0, tilt: 0.5 });
    if (!running()) render();
  });
  host.addEventListener("pointercancel", () => { drag.on = false; });
  host.addEventListener("pointerleave", () => {
    picked = -1;
    Charts.hideTip();
  });
}

// --- start ----------------------------------------------------------------------------

function start() {
  try {
    renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false, powerPreference: "high-performance" });
  } catch {
    return false;
  }
  pace = new Pace(renderer, "overview");
  renderer.domElement.setAttribute("aria-hidden", "true");
  host.prepend(renderer.domElement);
  build();
  glow = new Glow(renderer, shared.time);
  glow.under(parts.sky);
  glow.prepare(scene, camera);
  renderer.domElement.addEventListener("webglcontextlost", (event) => event.preventDefault());
  renderer.domElement.addEventListener("webglcontextrestored", () => {
    pace.renew();
    resize();
  });
  new ResizeObserver(resize).observe(host);
  onOtherScreen(resize);
  const heading = new ResizeObserver(() => { measureNames(); cover(); });
  [host, ...OVER].forEach((part) => heading.observe(part));
  new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    wake();
  }).observe(host);
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("motion-change", wake);
  const button = document.querySelector("#scenePause");
  button.addEventListener("click", () => {
    if (!motion.paused && !pace.weak) return motion.set(true);
    pace.again();
    if (motion.paused) motion.set(false);
  });
  button.addEventListener("pointerenter", () => { button.title = pace.report; });
  bindPointer();
  return true;
}

// items: [{ name, title, short, value 0..1, color, lights, lit, alarm, off, rows, open(place on the picture) }], streams: [{ to, color, seed, out, back }],
// rings: [{ value 0..1, color }] on the dial around the core
function update(next) {
  if (!renderer) return;
  const same = next.items.length === names.length && next.items.every((item, index) => item.name === names[index]);
  items = next.items;
  streams = next.streams.slice(0, MOST_STREAMS);
  rings = next.rings || [];
  load = Math.min(Math.max(next.load || 0, 0), 1);
  if (!same) rebuild();
  if (letter(items.map((item) => item.short || item.name)) || !same) measureNames();
  paint();
  parts.swarm.geometry.setDrawRange(0, Math.min(next.waiting || 0, MOST_WAITING));
  if (picked >= items.length) picked = -1;
  wake();
}

if (host && start()) {
  window.ClusterScene = { update };
  window.dispatchEvent(new CustomEvent("cluster-scene-ready"));
}
