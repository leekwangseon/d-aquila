// The core in the middle of the live picture, and the signals between it and the columns.
// Signals run both ways: out of the core over the upper lane, back to it over the lower one. The more a column
// is in use, the more signals there are and the faster they run. cluster3d.js decides where everything stands.
import * as THREE from "./vendor/three/three.module.min.js";
import { HEAD, instanced, LIGHT, POINT_FRAGMENT, points, shade } from "./scene-kit.js";

export const CORE = 2.5; // height above the floor
const SHELL = 1.2; // radius of the shell of hexagons
const PORTS = 8; // so many signals are seen when they reach the shell
const RINGS = 5; // resources that the dial around the core can show
const FEW = 12; // up to here every lane is a twisted cable
const BOLTS = 9;

// --- shaders -------------------------------------------------------------------

const CORE_HEAD = `
  ${HEAD}
  uniform float surge;
  float hash(vec3 p) {
    p = fract(p * vec3(0.1031, 0.1130, 0.0973));
    p += dot(p, p.yxz + 33.33);
    return fract((p.x + p.y) * p.z);
  }
  float noise(vec3 p) {
    vec3 i = floor(p);
    vec3 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    vec2 o = vec2(1.0, 0.0);
    float low = mix(mix(hash(i), hash(i + o.xyy), f.x), mix(hash(i + o.yxy), hash(i + o.xxy), f.x), f.y);
    float high = mix(mix(hash(i + o.yyx), hash(i + o.xyx), f.x), mix(hash(i + o.yxx), hash(i + o.xxx), f.x), f.y);
    return mix(low, high, f.z);
  }
  float cloud(vec3 p) {
    return 0.56 * noise(p) + 0.29 * noise(p * 2.1 + 7.3) + 0.15 * noise(p * 4.4 + 1.7);
  }
  // Calm, busy, full: always blue, and the brighter the more there is to do. Red is kept for what is broken.
  vec3 mood() {
    vec3 busy = vec3(0.03, 0.34, 1.0);
    return load < 0.6 ? mix(vec3(0.01, 0.17, 0.72), busy, load / 0.6) : mix(busy, vec3(0.20, 0.66, 1.0), (load - 0.6) / 0.4);
  }
`;

const PLASMA_VERTEX = `
  ${CORE_HEAD}
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    vec3 p = normalize(position);
    float swell = sin(p.x * 5.0 + surge * 1.1) * sin(p.y * 6.0 - surge * 0.9) * sin(p.z * 5.0 + surge * 0.8);
    vec3 spot = p * (0.74 + 0.035 * sin(surge * 2.6) * load + swell * (0.03 + 0.05 * load)) + vec3(0.0, ${CORE.toFixed(2)}, 0.0);
    vNormal = p;
    vView = cameraPosition - spot;
    gl_Position = projectionMatrix * viewMatrix * vec4(spot, 1.0);
  }
`;

const PLASMA_FRAGMENT = `
  ${CORE_HEAD}
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    vec3 n = normalize(vNormal);
    float facing = max(dot(n, normalize(vView)), 0.0);
    float rim = pow(max(1.0 - facing, 0.0), 2.4);
    vec3 q = n * 2.0 + vec3(0.0, -surge * 0.24, surge * 0.10);
    float drift = cloud(q + cloud(q * 1.6 + surge * 0.13) * 1.6);
    float veins = pow(max(1.0 - abs(2.0 * cloud(q * 1.8 + drift * 1.5) - 1.0), 0.0), 11.0);
    vec3 tone = mood();
    vec3 deep = mix(tone, vec3(0.01, 0.08, 0.80), 0.55);
    vec3 color = mix(deep, tone, smoothstep(0.3, 0.7, drift)) * (0.05 + 0.95 * drift * drift) + tone * rim * 1.5;
    color += mix(tone, vec3(0.8, 0.95, 1.0), 0.34) * veins * 0.9;
    color += mix(tone, vec3(0.62, 0.86, 1.0), 0.45) * pow(facing, 7.0) * (0.22 + 0.10 * sin(surge * 2.6));
    gl_FragColor = vec4(color, 1.0);
  }
`;

// Rays around the core, always turned to the viewer.
const CORONA_VERTEX = `
  varying vec2 vSpot;
  void main() {
    vSpot = position.xy;
    vec4 seen = viewMatrix * vec4(0.0, ${CORE.toFixed(2)}, 0.0, 1.0);
    seen.xy += position.xy;
    gl_Position = projectionMatrix * seen;
  }
`;

const CORONA_FRAGMENT = `
  ${CORE_HEAD}
  varying vec2 vSpot;
  void main() {
    float r = length(vSpot);
    vec2 way = vSpot / max(r, 0.001);
    float rays = cloud(vec3(way * 3.4, surge * 0.17));
    float fine = noise(vec3(way * 11.0, surge * 0.4 - r * 0.6));
    float light = exp(-max(r - 0.66, 0.0) * 2.3) * (0.07 + 1.5 * pow(rays, 3.4) + 0.30 * pow(fine, 4.0));
    light *= smoothstep(3.4, 1.6, r) * (0.7 + 0.8 * load);
    float flare = exp(-abs(vSpot.y) * 30.0) * exp(-abs(vSpot.x) * 1.1) * smoothstep(3.4, 2.4, abs(vSpot.x));
    gl_FragColor = vec4(mood() * light + mix(mood(), vec3(0.6, 0.85, 1.0), 0.4) * flare * (0.16 + 0.22 * load), 1.0);
  }
`;

// A shell of hexagons. In every triangle of the ball the corner that is nearest tells to which hexagon a point belongs.
const SHELL_VERTEX = `
  attribute vec3 part;
  attribute vec3 one;
  attribute vec3 two;
  attribute vec3 three;
  varying vec3 vPart;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec3 vOne;
  flat varying vec3 vTwo;
  flat varying vec3 vThree;
  void main() {
    mat3 turn = mat3(modelMatrix);
    vec4 spot = modelMatrix * vec4(position, 1.0);
    vPart = part;
    vNormal = turn * normalize(position);
    vView = cameraPosition - spot.xyz;
    vOne = turn * one;
    vTwo = turn * two;
    vThree = turn * three;
    gl_Position = projectionMatrix * viewMatrix * spot;
  }
`;

const SHELL_FRAGMENT = `
  ${CORE_HEAD}
  uniform vec4 ports[${PORTS}]; // from where a signal comes, and how long ago it arrived
  uniform vec3 tints[${PORTS}];
  varying vec3 vPart;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec3 vOne;
  flat varying vec3 vTwo;
  flat varying vec3 vThree;
  void main() {
    vec3 p = vPart;
    vec3 way = normalize(p.x > p.y && p.x > p.z ? vOne : p.y > p.z ? vTwo : vThree);
    float most = max(p.x, max(p.y, p.z));
    float gap = 2.0 * most + min(p.x, min(p.y, p.z)) - 1.0; // to the nearest border of the hexagon
    float line = smoothstep(fwidth(gap) * 1.4 + 0.05, 0.0, gap);
    float rim = pow(max(1.0 - abs(dot(normalize(vNormal), normalize(vView))), 0.0), 1.7);
    float own = hash(floor(way * 23.0 + 0.5));
    float glint = pow(max(sin(surge * (0.4 + own * 0.9) + own * 50.0), 0.0), 30.0);
    vec3 color = mood() * (line * (0.07 + 0.55 * rim) + glint * 0.32 * (1.0 - line) + rim * 0.05);
    for (int i = 0; i < ${PORTS}; i++) {
      float off = acos(clamp(dot(way, ports[i].xyz), -1.0, 1.0));
      float wave = exp(-abs(off - ports[i].w * 2.4) * 6.0) * exp(-ports[i].w * 3.4);
      color += tints[i] * wave * (0.30 + 1.1 * line);
    }
    gl_FragColor = vec4(color, 1.0);
  }
`;

// The dial: one ring for every resource, lit as far as the resource is in use.
const DIAL_VERTEX = `
  varying vec2 vSpot;
  void main() {
    vSpot = position.xy;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const DIAL_FRAGMENT = `
  ${CORE_HEAD}
  uniform vec4 rings[${RINGS}]; // color and how full
  uniform float count;
  varying vec2 vSpot;
  float band(float r, float at, float half_, float soft) {
    return smoothstep(half_ + soft, half_ - soft, abs(r - at));
  }
  void main() {
    float r = length(vSpot);
    if (r < 1.3 || r > 2.5) discard;
    float turn = fract(atan(vSpot.x, vSpot.y) / 6.2831853 + 1.0); // clockwise from the top
    float soft = fwidth(r) * 0.8;
    vec3 color = vec3(0.0);
    float at = 1.44;
    for (int i = 0; i < ${RINGS}; i++) {
      if (float(i) >= count) break;
      float full = rings[i].w;
      float cut = abs(fract(turn * 72.0) - 0.5) * 2.0;
      float lit = smoothstep(0.004, -0.004, turn - full);
      float run = fract(turn - surge * (0.10 + 0.04 * float(i)));
      float tip = exp(-abs(turn - full) * 90.0) + exp(-turn * 160.0) * step(0.004, full);
      float light = smoothstep(0.86, 0.70, cut) * (0.05 + lit * (0.42 + 1.1 * pow(run, 7.0))) + tip * 1.1;
      color += rings[i].rgb * light * band(r, at, 0.040, soft);
      at += 0.112;
    }
    at += 0.03;
    vec3 tone = mood();
    float ticks = step(0.72, fract((turn + surge * 0.008) * 144.0)) * (0.25 + 0.75 * step(0.88, fract((turn + surge * 0.008) * 12.0)));
    color += tone * ticks * band(r, at, 0.030, soft) * 0.55;
    float arcs = pow(fract(turn * 3.0 + surge * 0.12), 5.0);
    color += tone * (0.10 + 1.5 * arcs) * band(r, at + 0.085, 0.008, soft);
    float wave = fract(surge * 0.21);
    color += tone * exp(-abs(r - 1.3 - wave * 1.2) * 26.0) * exp(-wave * 3.0) * 0.5;
    gl_FragColor = vec4(color * smoothstep(2.5, 2.3, r), 1.0);
  }
`;

const ORBIT_VERTEX = `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const ORBIT_FRAGMENT = `
  ${CORE_HEAD}
  uniform vec3 tint;
  uniform float way;
  varying vec2 vUv;
  void main() {
    float tail = fract((vUv.x - surge * way) * 2.0 * sign(way));
    gl_FragColor = vec4(tint * (0.06 + 2.6 * pow(tail, 9.0)) + vec3(0.8) * pow(tail, 60.0), 1.0);
  }
`;

const BEAM_FRAGMENT = `
  ${CORE_HEAD}
  varying vec2 vUv;
  void main() {
    float twist = vUv.x * 6.2831853;
    float strands = pow(max(0.5 + 0.5 * sin(twist * 2.0 + vUv.y * 15.0 - surge * 3.4), 0.0), 6.0);
    float drops = pow(fract(vUv.y * 2.5 + surge * 0.9), 6.0);
    float ends = 0.30 + 1.1 * pow(vUv.y, 3.0);
    gl_FragColor = vec4(mood() * (0.05 + 0.55 * strands + 0.32 * drops) * ends * smoothstep(0.0, 0.45, vUv.y), 1.0);
  }
`;

// What the beam draws on the floor.
const BASE_FRAGMENT = `
  ${CORE_HEAD}
  varying vec2 vSpot;
  float track(float r, float at, float half_, float soft) {
    return smoothstep(half_ + soft, half_ - soft, abs(r - at));
  }
  void main() {
    float r = length(vSpot);
    if (r > 1.85) discard;
    float turn = fract(atan(vSpot.x, vSpot.y) / 6.2831853 + 1.0);
    float soft = fwidth(r);
    float light = 0.55 * exp(-r * 2.6);
    light += track(r, 0.62, 0.05, soft) * step(0.3, fract(turn * 6.0 + surge * 0.05)) * 0.55;
    light += track(r, 0.92, 0.018, soft) * (0.2 + 1.1 * pow(fract(turn * 2.0 - surge * 0.13), 4.0));
    light += track(r, 1.22, 0.05, soft) * step(0.55, fract(turn * 48.0 - surge * 0.1)) * 0.32;
    light += track(r, 1.55, 0.014, soft) * (0.15 + 1.3 * pow(fract(turn * 3.0 + surge * 0.09), 6.0));
    float wave = fract(surge * 0.32);
    light += exp(-abs(r - wave * 1.85) * 11.0) * (1.0 - wave) * 0.6;
    gl_FragColor = vec4(mood() * light * smoothstep(1.85, 1.6, r), 1.0);
  }
`;

const RIBBON = `
  // A line that is equally wide everywhere on the screen.
  vec4 ribbon(vec3 at, vec3 next, float wide) {
    vec4 here = projectionMatrix * viewMatrix * vec4(at, 1.0);
    vec4 there = projectionMatrix * viewMatrix * vec4(next, 1.0);
    vec2 way = normalize((there.xy / there.w - here.xy / here.w) * screen + 1e-5);
    here.xy += vec2(-way.y, way.x) * edge * wide / screen * 2.0 * here.w;
    return here;
  }
`;

// Small lightning between the core and its shell.
const BOLT_VERTEX = `
  ${CORE_HEAD}
  uniform vec2 screen;
  attribute float edge;
  attribute float number;
  varying float vLight;
  varying float vEdge;
  ${RIBBON}
  vec3 pick(float slot, float kind) {
    return normalize(vec3(hash(vec3(slot, number, kind)), hash(vec3(number, slot, kind + 3.0)), hash(vec3(slot + 5.0, kind, number))) - 0.5 + 1e-3);
  }
  vec3 bolt(float t, vec3 from, vec3 to, float slot) {
    vec3 shake = vec3(noise(vec3(t * 6.0, slot, number)), noise(vec3(t * 6.0, slot + 9.0, number)), noise(vec3(t * 6.0, slot, number + 9.0))) - 0.5;
    shake += 0.3 * (vec3(noise(vec3(t * 17.0, slot, number + 4.0)), noise(vec3(t * 17.0, slot + 5.0, number)), noise(vec3(t * 17.0, slot + 2.0, number + 7.0))) - 0.5);
    return mix(from * 0.72, to * ${SHELL.toFixed(2)}, t) + shake * 0.36 * sin(3.1416 * t) + vec3(0.0, ${CORE.toFixed(2)}, 0.0);
  }
  void main() {
    float clock = surge * 1.9 + number * 0.37;
    float slot = floor(clock);
    vec3 from = pick(slot, 1.0);
    vec3 to = normalize(from + pick(slot, 2.0) * 1.1);
    float t = position.x;
    vLight = exp(-fract(clock) * 4.0) * step(hash(vec3(slot, number, 7.0)), 0.35 + 0.65 * load);
    vEdge = edge;
    gl_Position = ribbon(bolt(t, from, to, slot), bolt(t + 0.012, from, to, slot), 1.4);
  }
`;

const BOLT_FRAGMENT = `
  ${CORE_HEAD}
  varying float vLight;
  varying float vEdge;
  void main() {
    gl_FragColor = vec4(mix(mood(), vec3(0.75, 0.92, 1.0), 0.6) * vLight * (1.0 - 0.8 * abs(vEdge)) * 1.9, 1.0);
  }
`;

// The way from the core (0) to the top of a column (1). way: 1 for signals that leave the core, -1 for those that come back.
const CURVE = `
  vec3 along(float t, vec3 goal, float seed, float way) {
    vec3 start = vec3(0.0, ${CORE.toFixed(2)}, 0.0);
    float gap = max(length(goal.xz), 0.01);
    vec2 side = vec2(-goal.z, goal.x) / gap;
    float bend = (seed - 0.5) * 0.35 * gap + way * (0.16 + 0.085 * gap);
    float up = way > 0.0 ? 0.95 + gap * 0.26 : 0.10 + gap * 0.10;
    vec3 middle = vec3(goal.x * 0.42 + side.x * bend, max(goal.y, start.y) + up, goal.z * 0.42 + side.y * bend);
    return mix(mix(start, middle, t), mix(middle, goal, t), t);
  }
`;

const LANE_VERTEX = `
  ${HEAD}
  uniform vec2 screen;
  attribute float edge;
  attribute vec3 goal;
  attribute vec3 tint;
  attribute vec3 lane; // seed, way, angle of the strand (below zero: only one)
  attribute vec2 run;  // how far the first signal is, how strong
  varying vec3 vTint;
  varying float vPart;
  varying float vEdge;
  varying float vStrand;
  flat varying vec2 vRun;
  ${CURVE}
  ${RIBBON}
  vec3 strand(float t) {
    vec3 here = along(t, goal, lane.x, lane.y);
    if (lane.z < 0.0) return here;
    vec3 ahead = normalize(along(t + 0.02, goal, lane.x, lane.y) - here);
    vec3 side = normalize(cross(ahead, vec3(0.0, 1.0, 0.001)));
    float turn = lane.z + t * 19.0 - time * 1.4 * lane.y;
    float reach = (0.045 + 0.05 * run.y) * smoothstep(0.0, 0.16, t) * smoothstep(1.0, 0.88, t);
    return here + (side * cos(turn) + cross(side, ahead) * sin(turn)) * reach;
  }
  void main() {
    float t = position.x;
    vTint = tint;
    vPart = lane.y > 0.0 ? t : 1.0 - t;
    vEdge = edge;
    vStrand = lane.z < 0.0 ? 1.0 : 0.62;
    vRun = run;
    gl_Position = ribbon(strand(t), strand(t + 0.01), 2.2);
  }
`;

const LANE_FRAGMENT = `
  uniform float calm;
  varying vec3 vTint;
  varying float vPart;
  varying float vEdge;
  varying float vStrand;
  flat varying vec2 vRun;
  void main() {
    float behind = fract(vRun.x - vPart);
    float second = fract(vRun.x + 0.5 - vPart);
    float light = 0.06 + 0.13 * vRun.y + (0.55 + 1.1 * vRun.y) * (exp(-behind * 10.0) + 0.6 * exp(-second * 13.0));
    light *= smoothstep(0.0, 0.05, vPart) * (1.0 - 0.75 * abs(vEdge)) * vStrand;
    gl_FragColor = vec4(vTint * light * 1.5 * calm, 1.0);
  }
`;

const PACKET_VERTEX = `
  ${HEAD}
  uniform float pixels;
  uniform float calm;
  attribute vec3 goal;
  attribute vec3 tint;
  attribute vec3 lane; // seed, way, place in the row
  attribute float rank;
  attribute vec2 run;
  varying vec3 vTint;
  varying float vLight;
  ${CURVE}
  void main() {
    float s = fract(run.x + lane.z);
    vec3 spot = along(lane.y > 0.0 ? s : 1.0 - s, goal, lane.x, lane.y);
    float first = step(rank, 0.0);
    vec4 seen = viewMatrix * vec4(spot, 1.0);
    vTint = tint;
    vLight = calm * step(rank, 0.12 + 0.88 * run.y) * (0.75 + 0.75 * first) * smoothstep(0.0, 0.05, s) * smoothstep(1.0, 0.96, s);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * mix(0.09 + 0.07 * fract(rank * 7.3), 0.27, first) / -seen.z;
  }
`;

// A ring runs over the top of a column whenever a signal arrives.
const SPLASH_VERTEX = `
  attribute vec3 goal;
  attribute vec3 tint;
  attribute vec2 run;
  varying vec2 vSpot;
  varying vec3 vTint;
  flat varying vec2 vRun;
  void main() {
    vSpot = position.xz;
    vTint = tint;
    vRun = run;
    gl_Position = projectionMatrix * viewMatrix * vec4(position.x + goal.x, goal.y - 0.06, position.z + goal.z, 1.0);
  }
`;

const SPLASH_FRAGMENT = `
  varying vec2 vSpot;
  varying vec3 vTint;
  flat varying vec2 vRun;
  void main() {
    vec2 q = abs(vSpot);
    float d = max(q.y, q.y * 0.5 + q.x * 0.8660254);
    float light = 0.0;
    for (int i = 0; i < 2; i++) {
      float age = fract(vRun.x + 0.5 * float(i));
      light += exp(-abs(d - age * 2.6) * 13.0) * exp(-age * 5.5) * (i == 0 ? 1.0 : 0.6);
    }
    gl_FragColor = vec4(vTint * light * (0.5 + 1.1 * vRun.y) * smoothstep(1.1, 0.8, d), 1.0);
  }
`;

// --- building -----------------------------------------------------------------

// The pieces of a ribbon from 0 to 1. The shader decides where it runs.
function strip(pieces) {
  const [spots, edges, index] = [[], [], []];
  for (let i = 0; i <= pieces; i += 1) {
    spots.push(i / pieces, 0, 0, i / pieces, 0, 0);
    edges.push(-1, 1);
    if (i < pieces) index.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2);
  }
  const geometry = new THREE.InstancedBufferGeometry();
  geometry.setIndex(index);
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(spots, 3));
  geometry.setAttribute("edge", new THREE.Float32BufferAttribute(edges, 1));
  geometry.instanceCount = 0;
  return geometry;
}

function shell() {
  const shape = new THREE.IcosahedronGeometry(SHELL, 3);
  const { array, count } = shape.attributes.position;
  const [part, ...corners] = [[], [], [], []];
  for (let first = 0; first < count; first += 3) {
    for (let own = 0; own < 3; own += 1) {
      part.push(...[0, 1, 2].map((corner) => Number(corner === own)));
      corners.forEach((list, corner) => list.push(...array.slice((first + corner) * 3, (first + corner) * 3 + 3)));
    }
  }
  [["part", part], ["one", corners[0]], ["two", corners[1]], ["three", corners[2]]].forEach(([name, values]) => shape.setAttribute(name, new THREE.Float32BufferAttribute(values, 3)));
  return shape;
}

const speedOf = (power) => 0.10 + 0.34 * power; // rounds of a signal in a second

export class Core {
  // add(geometry, look, order, kind) puts something into the picture, material(...) makes its look.
  constructor(add, material) {
    this.surge = { value: 0 };
    this.ports = { value: Array.from({ length: PORTS }, () => new THREE.Vector4(0, 1, 0, 1)) };
    this.tints = { value: Array.from({ length: PORTS }, () => new THREE.Color(0, 0, 0)) };
    this.rings = { value: Array.from({ length: RINGS }, () => new THREE.Vector4(0, 0, 0, 0)) };
    this.count = { value: 0 };
    this.calm = { value: 1 }; // many signals at once must not hide the core
    this.fill = []; // how full the rings of the dial are going to be
    this.streams = [];
    this.lanes = [];
    const own = { surge: this.surge };
    const both = { ...LIGHT, side: THREE.DoubleSide };

    add(new THREE.IcosahedronGeometry(1, 20), material(PLASMA_VERTEX, PLASMA_FRAGMENT, own), 0);
    add(new THREE.PlaneGeometry(7, 7), material(CORONA_VERTEX, CORONA_FRAGMENT, own, LIGHT), 2);
    this.shell = add(shell(), material(SHELL_VERTEX, SHELL_FRAGMENT, { ...own, ports: this.ports, tints: this.tints }, both), 5);
    this.dial = add(new THREE.PlaneGeometry(5, 5), material(DIAL_VERTEX, DIAL_FRAGMENT, { ...own, rings: this.rings, count: this.count }, both), 4);
    this.dial.rotation.order = "YXZ";
    this.orbits = [["#5cc8ff", 0.13, 1.15, 0.1], ["#5aa5ff", -0.11, 1.2, 2.2], ["#3f86f0", 0.09, 1.1, 4.3]].map(([color, way, lean, turn]) => {
      const orbit = add(new THREE.TorusGeometry(SHELL + 0.11, 0.009, 6, 160), material(ORBIT_VERTEX, ORBIT_FRAGMENT, { ...own, tint: { value: new THREE.Color(color) }, way: { value: way } }, LIGHT), 4);
      orbit.rotation.order = "YXZ";
      return Object.assign(orbit, { lean, turn });
    });
    [this.shell, this.dial, ...this.orbits].forEach((thing) => { thing.position.y = CORE; });

    const beam = add(new THREE.CylinderGeometry(0.10, 0.36, CORE - 0.7, 24, 1, true), material(ORBIT_VERTEX, BEAM_FRAGMENT, own, both), 3);
    beam.position.y = (CORE - 0.7) / 2;
    const base = add(new THREE.PlaneGeometry(3.7, 3.7), material(DIAL_VERTEX, BASE_FRAGMENT, own, LIGHT), 3);
    base.rotation.x = -Math.PI / 2;
    base.position.y = 0.01;

    const bolts = strip(40);
    bolts.setAttribute("number", instanced(Array.from({ length: BOLTS }, (_, index) => index), 1));
    bolts.instanceCount = BOLTS;
    add(bolts, material(BOLT_VERTEX, BOLT_FRAGMENT, own, both), 5);

    this.cables = strip(48);
    add(this.cables, material(LANE_VERTEX, LANE_FRAGMENT, { calm: this.calm }, both), 5);
    this.packets = add(points({}, 1), material(PACKET_VERTEX, POINT_FRAGMENT, { calm: this.calm }, LIGHT), 6, THREE.Points);
    const top = new THREE.PlaneGeometry(2.4, 2.4).rotateX(-Math.PI / 2);
    this.splashes = new THREE.InstancedBufferGeometry();
    this.splashes.index = top.index;
    this.splashes.setAttribute("position", top.attributes.position);
    this.splashes.instanceCount = 0;
    add(this.splashes, material(SPLASH_VERTEX, SPLASH_FRAGMENT, {}, LIGHT), 6);
  }

  // streams: [{ key, x, z, color, seed, out, back }], out and back from 0 to 1. rings: [{ value, color }]
  connect(streams, rings) {
    const old = new Map(this.lanes.map((lane) => [lane.key, lane]));
    this.streams = streams;
    this.lanes = streams.flatMap((stream) => [1, -1].map((way) => {
      const key = `${stream.key} ${way}`;
      const before = old.get(key);
      // Small loads would not be seen at all, so the signals grow faster at the beginning.
      const goal = Math.sqrt(Math.min(Math.max((way > 0 ? stream.out : stream.back) || 0, 0), 1));
      return { key, stream, way, goal, power: before?.power ?? goal, phase: before?.phase ?? (stream.seed * 7 + (way > 0 ? 0 : 0.37)) % 1 };
    }));
    const { lanes } = this;
    const strands = streams.length <= FEW ? [0, 2.094, 4.189] : [-1];
    const each = Math.min(Math.max(Math.floor(440 / Math.max(lanes.length, 1)), 2), 18);
    const tintOf = ({ stream, way }) => (way > 0 ? shade(stream.color) : shade(stream.color).map((part) => part * 0.62 + 0.16));
    const goalOf = ({ stream }) => [stream.x, 0, stream.z];

    this.cables.dispose();
    const twisted = lanes.flatMap((lane) => strands.map((angle) => ({ lane, angle })));
    this.cables.lanes = twisted.map(({ lane }) => lane);
    this.cables.setAttribute("goal", instanced(twisted.flatMap(({ lane }) => goalOf(lane)), 3));
    this.cables.setAttribute("tint", instanced(twisted.flatMap(({ lane }) => tintOf(lane)), 3));
    this.cables.setAttribute("lane", instanced(twisted.flatMap(({ lane, angle }) => [lane.stream.seed, lane.way, angle]), 3));
    this.cables.setAttribute("run", instanced(twisted.flatMap(() => [0, 0]), 2));
    this.cables.instanceCount = twisted.length;

    this.packets.geometry.dispose();
    const packets = lanes.flatMap((lane) => Array.from({ length: each }, (_, index) => ({ lane, place: index / each, rank: index ? ((index * 0.618 + lane.stream.seed) % 1) * 0.96 + 0.04 : 0 })));
    const values = (list, size) => new THREE.Float32BufferAttribute(list, size);
    this.packets.geometry = points({
      goal: values(packets.flatMap(({ lane }) => goalOf(lane)), 3), tint: values(packets.flatMap(({ lane }) => tintOf(lane)), 3),
      lane: values(packets.flatMap(({ lane, place }) => [lane.stream.seed, lane.way, place]), 3), rank: values(packets.map(({ rank }) => rank), 1),
      run: values(packets.flatMap(() => [0, 0]), 2)
    }, packets.length);
    this.packets.geometry.lanes = packets.map(({ lane }) => lane);

    this.splashes.dispose();
    const arrivals = lanes.filter((lane) => lane.way > 0);
    this.splashes.lanes = arrivals;
    this.splashes.setAttribute("goal", instanced(arrivals.flatMap(goalOf), 3));
    this.splashes.setAttribute("tint", instanced(arrivals.flatMap(tintOf), 3));
    this.splashes.setAttribute("run", instanced(arrivals.flatMap(() => [0, 0]), 2));
    this.splashes.instanceCount = arrivals.length;

    const back = lanes.filter((lane) => lane.way < 0);
    this.arrivals = back.length <= PORTS ? back : Array.from({ length: PORTS }, (_, index) => back[Math.floor((index * back.length) / PORTS)]);
    this.tints.value.forEach((color, index) => (this.arrivals[index] ? color.set(this.arrivals[index].stream.color) : color.setRGB(0, 0, 0)));

    this.fill = rings.slice(0, RINGS).map((ring) => Math.min(Math.max(ring.value || 0, 0), 1));
    this.count.value = this.fill.length;
    rings.slice(0, RINGS).forEach((ring, index) => {
      const [red, green, blue] = shade(ring.color);
      this.rings.value[index].set(red, green, blue, this.rings.value[index].w);
    });
  }

  // The tops of the columns moved. height: of the column that a stream belongs to
  lift(height) {
    [this.cables, this.packets.geometry, this.splashes].forEach((geometry) => {
      const { goal } = geometry.attributes;
      if (!goal) return;
      geometry.lanes.forEach((lane, index) => goal.setY(index, height(lane.stream) + 0.1));
      goal.needsUpdate = true;
    });
    this.arrivals?.forEach((lane, index) => {
      // Where the lower lane leaves the shell.
      const { x, z } = lane.stream;
      const { x: right, y: up, z: ahead } = new THREE.Vector3(x * 0.42, Math.max(height(lane.stream) - CORE, 0) + 0.3, z * 0.42).normalize();
      this.ports.value[index].set(right, up, ahead, lane.phase);
    });
  }

  // part: how much of the way to the new values is made now, 1 at once
  move(seconds, load, part) {
    this.surge.value += seconds * (0.7 + 1.5 * load);
    this.lanes.forEach((lane) => {
      lane.power += (lane.goal - lane.power) * part;
      lane.phase = (lane.phase + seconds * speedOf(lane.power)) % 1;
    });
    [this.cables, this.packets.geometry, this.splashes].forEach((geometry) => {
      const { run } = geometry.attributes;
      if (!run) return;
      geometry.lanes.forEach((lane, index) => run.setXY(index, lane.phase, lane.power));
      run.needsUpdate = true;
    });
    this.arrivals?.forEach((lane, index) => { this.ports.value[index].w = lane.phase; });
    this.fill.forEach((value, index) => { this.rings.value[index].w += (value - this.rings.value[index].w) * part; });
  }

  // The dial always shows its face, whatever side the viewer is on. unit: pixels that one unit of length takes
  turn(yaw, unit) {
    const surge = this.surge.value;
    this.calm.value = Math.min(Math.sqrt((26 * Math.min(unit / 40, 1)) / Math.max(this.lanes.length, 1)), 1);
    this.dial.rotation.set(-Math.PI / 2 + 0.36 + Math.sin(surge * 0.21) * 0.05, yaw + Math.sin(surge * 0.17) * 0.05, 0);
    this.shell.rotation.set(surge * 0.05, surge * 0.09, 0);
    this.orbits.forEach((orbit) => orbit.rotation.set(orbit.lean + Math.sin(surge * 0.2 + orbit.turn) * 0.25, orbit.turn + surge * 0.12, 0));
  }
}
