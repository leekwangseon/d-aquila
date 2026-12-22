// The living picture at the top of the overview. Every column is a node: its height is the CPU in use
// and the lights above it are its GPUs. Streams of light are running jobs, the swarm around the core
// is jobs that wait. dashboards.js decides what is shown; without WebGL the picture stays hidden.
import * as THREE from "./vendor/three/three.module.min.js";

const STEP = 1.5; // from one cell of the floor to the next
const ROW = STEP * 0.8660254; // from one row of cells to the next
const TALL = 3; // height of a column at 100%
const CORE = 2.5; // height of the core above the floor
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
let streams = [];
let picked = -1;
let frame = 0;
let last = 0;
let clock = 0;
let pace = 0;
let visible = false;
let slow = 0;
let quality = 1;
let weak = false;
const view = { yaw: 0, tilt: 0.5, far: 14, near: 1.5, wide: 4 };
const drag = { on: false, moved: 0, x: 0, y: 0 };

// --- shaders (pow of a number below zero has no result, so everything is kept at zero or more) ---

const HEAD = `
  uniform float time;
  uniform float load;
`;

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

const POINT_FRAGMENT = `
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float d = length(gl_PointCoord - 0.5) * 2.0;
    if (d > 1.0) discard;
    float light = exp(-d * d * 5.0) + 0.9 * smoothstep(0.34, 0.12, d);
    gl_FragColor = vec4((vTint + vec3(0.5) * smoothstep(0.3, 0.0, d)) * light * vLight, 1.0);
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

const CURVE = `
  vec3 along(float t, vec3 goal, float seed) {
    vec3 start = vec3(0.0, ${CORE.toFixed(2)}, 0.0);
    float gap = length(goal.xz);
    vec3 middle = vec3(goal.x * 0.42 - goal.z * (seed - 0.5) * 0.35, max(goal.y, start.y) + 0.9 + gap * 0.24, goal.z * 0.42 + goal.x * (seed - 0.5) * 0.35);
    return mix(mix(start, middle, t), mix(middle, goal, t), t);
  }
`;

const STREAM_VERTEX = `
  ${HEAD}
  uniform vec2 screen;
  attribute float edge;
  attribute vec3 goal;
  attribute vec3 tint;
  attribute float seed;
  varying vec3 vTint;
  varying float vPart;
  varying float vSeed;
  varying float vEdge;
  ${CURVE}
  void main() {
    float t = position.x;
    vec4 here = projectionMatrix * viewMatrix * vec4(along(t, goal, seed), 1.0);
    vec4 next = projectionMatrix * viewMatrix * vec4(along(t + 0.01, goal, seed), 1.0);
    vec2 way = normalize((next.xy / next.w - here.xy / here.w) * screen + 1e-5);
    here.xy += vec2(-way.y, way.x) * edge * 2.4 / screen * 2.0 * here.w;
    vTint = tint;
    vPart = t;
    vSeed = seed;
    vEdge = edge;
    gl_Position = here;
  }
`;

const STREAM_FRAGMENT = `
  ${HEAD}
  varying vec3 vTint;
  varying float vPart;
  varying float vSeed;
  varying float vEdge;
  void main() {
    float speed = 0.16 + vSeed * 0.12;
    float behind = fract(time * speed + vSeed * 7.0 - vPart);
    float second = fract(time * speed + vSeed * 7.0 + 0.5 - vPart);
    float light = 0.09 + 1.1 * exp(-behind * 11.0) + 0.5 * exp(-second * 15.0);
    light *= smoothstep(0.0, 0.05, vPart) * (1.0 - 0.75 * abs(vEdge));
    gl_FragColor = vec4(vTint * light * 1.5, 1.0);
  }
`;

const COMET_VERTEX = `
  ${HEAD}
  uniform float pixels;
  attribute vec3 goal;
  attribute vec3 tint;
  attribute float seed;
  varying vec3 vTint;
  varying float vLight;
  ${CURVE}
  void main() {
    float t = fract(time * (0.16 + seed * 0.12) + seed * 7.0);
    vec4 seen = viewMatrix * vec4(along(t, goal, seed), 1.0);
    vTint = tint;
    vLight = 1.5 * smoothstep(0.0, 0.08, t);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * 0.26 / -seen.z;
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
    vTint = mix(vec3(0.08, 0.75, 0.65), vec3(0.25, 0.4, 1.0), seed.w);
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
    vec3 teal = vec3(0.02, 0.50, 0.44);
    vec3 blue = vec3(0.05, 0.16, 0.75);
    vec3 color = mix(teal, blue, smoothstep(0.0, reach, far));
    float light = line * (0.24 + 1.7 * pulse) * fall + pulse * 0.07 * fall + 0.32 * exp(-far * 1.1);
    gl_FragColor = vec4(color * light, 1.0);
  }
`;

const CORE_VERTEX = `
  ${HEAD}
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vBump;
  void main() {
    vec3 p = position;
    float bump = sin(p.x * 4.0 + time * 1.3) * sin(p.y * 5.0 - time * 1.1) * sin(p.z * 4.0 + time * 0.9);
    bump += 0.5 * sin(p.y * 11.0 + time * 2.1) * sin(p.x * 9.0 - time * 1.7);
    vBump = bump;
    vec3 spot = p * (1.0 + bump * (0.05 + 0.07 * load)) + vec3(0.0, ${CORE.toFixed(2)}, 0.0);
    vNormal = normalize(p);
    vView = cameraPosition - spot;
    gl_Position = projectionMatrix * viewMatrix * vec4(spot, 1.0);
  }
`;

const CORE_FRAGMENT = `
  ${HEAD}
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vBump;
  void main() {
    float rim = pow(max(1.0 - max(dot(normalize(vNormal), normalize(vView)), 0.0), 0.0), 2.2);
    vec3 calm = vec3(0.02, 0.62, 0.55);
    vec3 busy = vec3(0.03, 0.20, 1.0);
    vec3 full = vec3(1.0, 0.12, 0.10);
    vec3 color = load < 0.6 ? mix(calm, busy, load / 0.6) : mix(busy, full, (load - 0.6) / 0.4);
    float veins = pow(max(1.0 - abs(sin(vBump * 5.0 + time * 0.7)), 0.0), 5.0);
    vec3 light = color * (0.14 + rim * 1.9 + veins * 0.75) + vec3(0.6, 0.9, 1.0) * (rim * 0.09 + veins * 0.035);
    gl_FragColor = vec4(light * (0.9 + 0.12 * sin(time * 2.0)), 1.0);
  }
`;

const RING_VERTEX = `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const RING_FRAGMENT = `
  ${HEAD}
  uniform vec3 tint;
  uniform float pace;
  varying vec2 vUv;
  void main() {
    float tail = fract(vUv.x - time * pace);
    float light = 0.14 + 2.0 * pow(tail, 6.0) + 0.5 * step(0.62, fract(vUv.x * 48.0)) * 0.4;
    gl_FragColor = vec4(tint * light, 1.0);
  }
`;

const BEAM_FRAGMENT = `
  ${HEAD}
  varying vec2 vUv;
  void main() {
    float flow = 0.7 + 0.3 * sin(vUv.y * 26.0 + time * 5.0);
    gl_FragColor = vec4(vec3(0.04, 0.55, 0.75) * flow * (0.10 + 0.5 * pow(abs(vUv.y - 0.45), 1.5)), 1.0);
  }
`;

const FULL_VERTEX = `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.99999, 1.0);
  }
`;

const SKY_FRAGMENT = `
  ${HEAD}
  uniform vec2 screen;
  uniform float yaw;
  varying vec2 vUv;
  float hash(vec2 p) {
    p = fract(p * vec2(123.34, 345.45));
    p += dot(p, p + 34.345);
    return fract(p.x * p.y);
  }
  float noise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
  }
  void main() {
    vec2 p = vec2((vUv.x - 0.5) * screen.x / screen.y + yaw * 0.9, vUv.y);
    vec3 color = mix(vec3(0.0016, 0.0030, 0.0090), vec3(0.0018, 0.0036, 0.0150), vUv.y);
    for (int i = 0; i < 3; i++) {
      float n = float(i);
      float sway = noise(vec2(p.x * (1.3 + n * 0.6) + time * 0.035 * (1.0 + n), n * 7.0 + time * 0.03));
      float foot = 0.42 + n * 0.10 + (sway - 0.5) * 0.42;
      float up = vUv.y - foot;
      float rays = 0.5 + 0.5 * noise(vec2(p.x * 16.0 + n * 9.0, time * 0.22));
      float veil = smoothstep(-0.02, 0.20, up) * exp(-max(up, 0.0) * (8.5 - n * 1.2)) * rays * rays;
      vec3 shade = i == 0 ? vec3(0.01, 0.34, 0.27) : i == 1 ? vec3(0.03, 0.12, 0.50) : vec3(0.24, 0.05, 0.44);
      color += shade * veil * 0.62;
    }
    vec2 tile = p * 34.0;
    vec2 cell = floor(tile);
    float chance = hash(cell);
    if (chance > 0.80) {
      vec2 spot = fract(tile) - 0.5 - (vec2(hash(cell + 3.1), hash(cell + 7.7)) - 0.5) * 0.7;
      float twinkle = 0.55 + 0.45 * sin(time * (0.6 + chance * 2.0) + chance * 90.0);
      color += vec3(0.75, 0.88, 1.0) * exp(-dot(spot, spot) * 900.0) * twinkle * (chance - 0.78) * 6.0 * smoothstep(0.25, 0.6, vUv.y);
    }
    gl_FragColor = vec4(color, 1.0);
  }
`;

const SHRINK_FRAGMENT = `
  uniform sampler2D picture;
  uniform vec2 texel;
  uniform float floorLight;
  varying vec2 vUv;
  void main() {
    vec3 c = texture2D(picture, vUv).rgb * 4.0;
    c += texture2D(picture, vUv + texel * vec2(1, 1)).rgb + texture2D(picture, vUv + texel * vec2(-1, 1)).rgb;
    c += texture2D(picture, vUv + texel * vec2(1, -1)).rgb + texture2D(picture, vUv + texel * vec2(-1, -1)).rgb;
    c /= 8.0;
    float light = max(c.r, max(c.g, c.b));
    gl_FragColor = vec4(min(c * max(light - floorLight, 0.0) / max(light, 1e-4), 12.0), 1.0);
  }
`;

const GROW_FRAGMENT = `
  uniform sampler2D picture;
  uniform vec2 texel;
  uniform float strength;
  varying vec2 vUv;
  void main() {
    vec3 c = texture2D(picture, vUv + texel * vec2(-1, 0)).rgb + texture2D(picture, vUv + texel * vec2(1, 0)).rgb;
    c += texture2D(picture, vUv + texel * vec2(0, -1)).rgb + texture2D(picture, vUv + texel * vec2(0, 1)).rgb;
    c += 2.0 * (texture2D(picture, vUv + texel * vec2(-0.5, 0.5)).rgb + texture2D(picture, vUv + texel * vec2(0.5, 0.5)).rgb);
    c += 2.0 * (texture2D(picture, vUv + texel * vec2(0.5, -0.5)).rgb + texture2D(picture, vUv + texel * vec2(-0.5, -0.5)).rgb);
    gl_FragColor = vec4(c / 12.0 * strength, 1.0);
  }
`;

const FINAL_FRAGMENT = `
  uniform sampler2D picture;
  uniform sampler2D halo;
  uniform float time;
  varying vec2 vUv;
  void main() {
    vec2 off = (vUv - 0.5) * dot(vUv - 0.5, vUv - 0.5) * 0.010;
    vec3 c = vec3(texture2D(picture, vUv + off).r, texture2D(picture, vUv).g, texture2D(picture, vUv - off).b);
    c += texture2D(halo, vUv).rgb;
    c = 1.0 - exp(-c * 1.35);
    c *= 1.0 - 0.55 * pow(length((vUv - 0.5) * vec2(1.05, 1.15)) * 1.25, 3.0);
    c = pow(max(c, 0.0), vec3(1.0 / 2.2));
    c += (fract(sin(dot(gl_FragCoord.xy + fract(time), vec2(12.9898, 78.233))) * 43758.5453) - 0.5) / 255.0;
    gl_FragColor = vec4(c, 1.0);
  }
`;

// --- building -----------------------------------------------------------------

function material(vertexShader, fragmentShader, uniforms = {}, options = {}) {
  return new THREE.ShaderMaterial({ vertexShader, fragmentShader, uniforms: { ...shared, ...uniforms }, ...options });
}

const LIGHT = { transparent: true, blending: THREE.AdditiveBlending, depthWrite: false };

function add(geometry, look, order = 0, kind = THREE.Mesh) {
  const thing = new kind(geometry, look);
  thing.frustumCulled = false;
  thing.renderOrder = order;
  scene.add(thing);
  return thing;
}

function random(count, size) {
  return new THREE.BufferAttribute(Float32Array.from({ length: count * size }, Math.random), size);
}

function points(attributes, count) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(count * 3), 3));
  Object.entries(attributes).forEach(([name, values]) => geometry.setAttribute(name, values));
  return geometry;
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

  add(new THREE.IcosahedronGeometry(0.8, 22), material(CORE_VERTEX, CORE_FRAGMENT), 0);
  parts.cage = add(new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(1.18, 1)), new THREE.LineBasicMaterial({ color: 0x1f6f8a, ...LIGHT }), 3, THREE.LineSegments);
  parts.cage.position.y = CORE;
  parts.rings = [[1.62, "#12b5a5", 0.16, 0.5], [1.86, "#3b93f7", -0.12, 1.25], [2.12, "#9a5af5", 0.09, 0.15]].map(([radius, color, pace, lean]) => {
    const ring = add(new THREE.TorusGeometry(radius, 0.014, 6, 200), material(RING_VERTEX, RING_FRAGMENT, { tint: { value: new THREE.Color(color) }, pace: { value: pace } }, LIGHT), 3);
    ring.position.y = CORE;
    ring.lean = lean;
    return ring;
  });
  const beam = add(new THREE.CylinderGeometry(0.07, 0.34, CORE, 20, 1, true), material(RING_VERTEX, BEAM_FRAGMENT, {}, { ...LIGHT, side: THREE.DoubleSide }), 3);
  beam.position.y = CORE / 2;

  parts.gpus = add(points({}, 1), material(GPU_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.comets = add(points({}, 1), material(COMET_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.swarm = add(points({ seed: random(MOST_WAITING, 4) }, MOST_WAITING), material(SWARM_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.swarm.geometry.setDrawRange(0, 0);
  add(points({ seed: random(420, 4) }, 420), material(DUST_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);

  // One ribbon, repeated for every stream.
  const pieces = 40;
  const spots = [];
  const edges = [];
  const index = [];
  for (let i = 0; i <= pieces; i += 1) {
    spots.push(i / pieces, 0, 0, i / pieces, 0, 0);
    edges.push(-1, 1);
    if (i < pieces) index.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2);
  }
  parts.streams = new THREE.InstancedBufferGeometry();
  parts.streams.setIndex(index);
  parts.streams.setAttribute("position", new THREE.Float32BufferAttribute(spots, 3));
  parts.streams.setAttribute("edge", new THREE.Float32BufferAttribute(edges, 1));
  parts.streams.instanceCount = 0;
  add(parts.streams, material(STREAM_VERTEX, STREAM_FRAGMENT, {}, { ...LIGHT, side: THREE.DoubleSide }), 5);
}

// Light spreads around bright things: the picture is made smaller step by step and added up again.
class Glow {
  constructor() {
    this.scene = new THREE.Scene();
    this.camera = new THREE.Camera();
    this.quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
    this.quad.frustumCulled = false;
    this.scene.add(this.quad);
    const flat = { depthTest: false, depthWrite: false };
    const make = (fragmentShader, uniforms, options = {}) => new THREE.ShaderMaterial({ vertexShader: FULL_VERTEX, fragmentShader, uniforms, ...flat, ...options });
    this.shrink = make(SHRINK_FRAGMENT, { picture: { value: null }, texel: { value: new THREE.Vector2() }, floorLight: { value: 0 } });
    this.grow = make(GROW_FRAGMENT, { picture: { value: null }, texel: { value: new THREE.Vector2() }, strength: { value: 1 } }, { transparent: true, blending: THREE.AdditiveBlending });
    this.final = make(FINAL_FRAGMENT, { picture: { value: null }, halo: { value: null }, time: shared.time });
    const fine = renderer.extensions.has("EXT_color_buffer_float") || renderer.extensions.has("EXT_color_buffer_half_float");
    const kind = { type: fine ? THREE.HalfFloatType : THREE.UnsignedByteType, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter };
    this.full = new THREE.WebGLRenderTarget(4, 4, { ...kind, samples: 4 });
    this.steps = Array.from({ length: 5 }, () => new THREE.WebGLRenderTarget(4, 4, { ...kind, depthBuffer: false }));
  }

  resize(width, height) {
    this.full.setSize(width, height);
    this.steps.forEach((target, index) => target.setSize(Math.max(width >> (index + 1), 2), Math.max(height >> (index + 1), 2)));
  }

  pass(look, target, source) {
    look.uniforms.picture.value = source.texture;
    look.uniforms.texel?.value.set(1 / source.width, 1 / source.height);
    this.quad.material = look;
    renderer.setRenderTarget(target);
    renderer.render(this.scene, this.camera);
  }

  render() {
    renderer.autoClear = true;
    renderer.setRenderTarget(this.full);
    renderer.render(scene, camera);
    let source = this.full;
    this.steps.forEach((target, index) => {
      this.shrink.uniforms.floorLight.value = index ? 0 : 0.42;
      this.pass(this.shrink, target, source);
      source = target;
    });
    renderer.autoClear = false;
    for (let index = this.steps.length - 1; index > 0; index -= 1) {
      this.grow.uniforms.strength.value = 0.86;
      this.pass(this.grow, this.steps[index - 1], this.steps[index]);
    }
    renderer.autoClear = true;
    this.final.uniforms.halo.value = this.steps[0].texture;
    this.pass(this.final, null, this.full);
  }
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

function instanced(values, size) {
  return new THREE.InstancedBufferAttribute(Float32Array.from(values), size);
}

const wanted = (item) => (item.off ? 0.16 : 0.2 + Math.min(Math.max(item.value || 0, 0), 1) * (TALL - 0.2));
const shade = (color) => new THREE.Color(color).toArray();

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
  labels.replaceChildren(...(items.length <= MOST_NAMES ? items : []).map((item) => {
    const label = document.createElement("span");
    label.textContent = item.short || item.name;
    return label;
  }));
}

// Three.js remembers how many copies the first drawing had. Without dispose() a new node or job would stay invisible.
function paint() {
  [parts.columns, parts.pads, parts.beacons, parts.streams].forEach((geometry) => geometry.dispose());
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

  const seeds = streams.map((stream) => stream.seed);
  const tints = streams.flatMap((stream) => shade(stream.color));
  const goals = streams.flatMap((stream) => [places[stream.to].x, levels[stream.to], places[stream.to].z]);
  parts.streams.setAttribute("goal", instanced(goals, 3));
  parts.streams.setAttribute("tint", instanced(tints, 3));
  parts.streams.setAttribute("seed", instanced(seeds, 1));
  parts.streams.instanceCount = streams.length;
  parts.comets.geometry.dispose();
  parts.comets.geometry = points({
    goal: new THREE.Float32BufferAttribute(goals, 3), tint: new THREE.Float32BufferAttribute(tints, 3), seed: new THREE.Float32BufferAttribute(seeds, 1)
  }, streams.length);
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
  [parts.streams, parts.comets.geometry].forEach((geometry) => {
    streams.forEach((stream, index) => geometry.attributes.goal.setY(index, levels[stream.to] + 0.1));
    geometry.attributes.goal.needsUpdate = true;
  });
}

function aim() {
  const yaw = view.yaw + (motion.paused ? 0 : Math.sin(clock * 0.13) * 0.3);
  const across = Math.tan((camera.fov * Math.PI) / 360) * camera.aspect;
  const [ahead, aside] = [Math.abs(Math.cos(yaw)), Math.abs(Math.sin(yaw))];
  const wide = view.wide * ahead + view.near * aside;
  const deep = view.near * ahead + view.wide * aside;
  const far = Math.max(wide / across + deep * 0.8, (deep + 5) * 1.28, 11);
  view.far += (far - view.far) * (running() ? 1 - Math.exp(-pace * 3.5) : 1);
  shared.away.value = view.far;
  camera.position.set(Math.sin(yaw) * Math.cos(view.tilt) * view.far, 1.1 + Math.sin(view.tilt) * view.far, Math.cos(yaw) * Math.cos(view.tilt) * view.far);
  camera.lookAt(0, 0.4, 0);
  camera.updateMatrixWorld();
  parts.sky.material.uniforms.yaw.value = yaw;
  parts.rings.forEach((ring, index) => ring.rotation.set(Math.PI / 2 + Math.sin(clock * 0.35 + index * 2) * 0.35 * ring.lean + ring.lean * 0.5, Math.cos(clock * 0.28 + index) * 0.3 * ring.lean, clock * 0.1));
  parts.cage.rotation.set(clock * 0.16, clock * 0.23, 0);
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
    const free = !hidden && shown.every((other) => Math.abs(other.x - x) > 34 || Math.abs(other.y - y) > 15);
    if (free) shown.push({ x, y });
    label.style.opacity = free ? 0.92 : 0;
    label.style.transform = `translate(-50%, -100%) translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    label.classList.toggle("picked", picked === index);
  });
}

function render() {
  shared.time.value = clock;
  aim();
  glow.render();
  name();
}

function resize() {
  if (!renderer || !host.clientWidth) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 1.75) * quality;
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
  if (!running()) render();
}

const running = () => visible && !motion.paused && !weak && !document.hidden && items.length > 0;

function tick(now) {
  frame = 0;
  if (!running()) return;
  frame = requestAnimationFrame(tick);
  const gap = now - last;
  if (gap < 14) return;
  last = now;
  const seconds = Math.min(gap / 1000, 0.1);
  clock += seconds;
  pace = seconds;
  raise(1 - Math.exp(-seconds * 2.6));
  render();
  // A slow computer gets a coarser picture, and at last one that stands still. Gaps of a window in the background do not count.
  if (gap > 250) return;
  slow = slow * 0.96 + gap * 0.04;
  if (slow > (quality > 0.8 ? 25 : 40)) {
    slow = 16;
    if (quality > 0.55) {
      quality -= 0.22;
      resize();
    } else {
      weak = true;
      motion.limit();
      settle();
    }
  }
}

// Shows the final state without movement.
function settle() {
  if (!renderer || !items.length || !host.clientWidth) return;
  levels = items.map(wanted);
  raise(1, true);
  render();
}

function wake() {
  const button = document.querySelector("#scenePause");
  button.setAttribute("aria-pressed", String(motion.paused));
  if (running() && !frame) {
    last = performance.now();
    frame = requestAnimationFrame(tick);
  } else if (!running() && visible) settle();
}

// --- pointer ----------------------------------------------------------------------

const ray = new THREE.Raycaster();
const foot = new THREE.Vector3();
const head = new THREE.Vector3();
const near = new THREE.Vector3();

function find(event) {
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
    if (drag.on) {
      const [x, y] = [event.clientX - drag.x, event.clientY - drag.y];
      drag.moved += Math.abs(x) + Math.abs(y);
      view.yaw -= x * 0.006;
      view.tilt = Math.min(Math.max(view.tilt + y * 0.004, 0.2), 1.2);
      Object.assign(drag, { x: event.clientX, y: event.clientY });
      if (!running()) render();
    }
    picked = drag.on && drag.moved > 6 ? -1 : find(event);
    host.style.cursor = drag.on ? "grabbing" : picked >= 0 && items[picked].open ? "pointer" : "grab";
    if (picked >= 0) Charts.showTip(event.clientX, event.clientY, items[picked].name, items[picked].rows);
    else Charts.hideTip();
  });
  host.addEventListener("pointerup", (event) => {
    drag.on = false;
    const index = find(event);
    if (drag.moved <= 6 && index >= 0) items[index].open?.();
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
  const gl = renderer.getContext();
  const about = gl.getExtension("WEBGL_debug_renderer_info");
  // Drawn by the processor, as on many remote desktops: one picture for every new state is enough.
  weak = /swiftshader|llvmpipe|software|basic render/i.test(about ? gl.getParameter(about.UNMASKED_RENDERER_WEBGL) : "");
  if (weak) {
    quality = 0.6;
    motion.limit();
  }
  renderer.domElement.setAttribute("aria-hidden", "true");
  host.prepend(renderer.domElement);
  build();
  glow = new Glow();
  renderer.domElement.addEventListener("webglcontextlost", (event) => event.preventDefault());
  renderer.domElement.addEventListener("webglcontextrestored", () => resize());
  new ResizeObserver(resize).observe(host);
  new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    wake();
  }).observe(host);
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("motion-change", wake);
  document.querySelector("#scenePause").addEventListener("click", () => motion.set(!motion.paused));
  bindPointer();
  return true;
}

// items: [{ name, short, value 0..1, color, lights, lit, alarm, off, rows, open }], streams: [{ to, color, seed }]
function update(next) {
  if (!renderer) return;
  const same = next.items.length === names.length && next.items.every((item, index) => item.name === names[index]);
  items = next.items;
  streams = next.streams.slice(0, MOST_STREAMS);
  shared.load.value = Math.min(Math.max(next.load || 0, 0), 1);
  if (!same) rebuild();
  paint();
  parts.swarm.geometry.setDrawRange(0, Math.min(next.waiting || 0, MOST_WAITING));
  if (picked >= items.length) picked = -1;
  wake();
}

if (host && start()) {
  window.ClusterScene = { update };
  window.dispatchEvent(new CustomEvent("cluster-scene-ready"));
}
