// The racks in 3D. Every server is drawn from what it reports: its height, the number of its GPUs and disks,
// and how busy they are. racks.js decides what stands where; this file draws it and tells what was clicked or dragged.
import * as THREE from "./vendor/three/three.module.min.js";
import { FULL_VERTEX, Glow, HEAD, instanced, LIGHT, onOtherScreen, Pace, POINT_FRAGMENT, points, random, shade, SKY_FRAGMENT } from "./scene-kit.js";
import { BEND, bend, Space, TILE } from "./space3d.js";

// One unit of length is 60 cm, the width of a rack. The tiles of the floor are half of that, so every rack covers whole tiles.
const DEEP = 1.5; // depth of a rack
const BODY = 1.22; // depth of a server
const FACE = 0.86; // width of a server
const UNIT = 0.0741; // height of one rack unit
const FOOT = 0.13; // where the first unit starts
const WIDE = FACE / UNIT; // width of a server in rack units
const AISLE = 3.5; // from one row of racks to the next
const ROW_LENGTH = 12;
const MOST_ROWS = 32;
const MOST_GPUS = 16;
const LONGEST_NAME = 18;
const SIDE = 0.503; // from the middle of a rack to its side panels
const PANEL = DEEP - 0.04; // depth of a side panel
// The logo on the side panels, cut out of the middle of its picture: pixels there, and its width on the panel.
const LOGO = { file: "./assets/dasan-logo.png", left: 195, top: 482, wide: 735, tall: 160, size: 1.12 };

const { motion } = Charts;
const host = document.querySelector("#rackStage");
const signs = document.querySelector("#rackSigns");
const head = [document.querySelector("#rackTitle"), document.querySelector("#rackTools")];
const shared = { time: { value: 0 }, pixels: { value: 800 }, sharp: { value: 1 }, screen: { value: new THREE.Vector2(1, 1) }, load: { value: 0.3 }, away: { value: 9 }, editing: { value: 0 }, globe: { value: new THREE.Vector4(0, 0, 0, 0) }, deep: { value: 0 }, rise: { value: Array(MOST_ROWS).fill(1) } };

let renderer = null;
let scene = null;
let camera = null;
let glow = null;
let parts = {};
let space = null;
let shown = { servers: [], racks: [], editing: false, picked: null, rack: null };
let spots = new Map(); // rack id -> { x, z, tall }
let now = []; // where every server is drawn at this moment
let goal = [];
let step = 1.5; // from one rack to the next
let extent = { x: 0, z: 0, wide: 1, deep: DEEP, tall: 3 };
let hover = -1;
let frame = 0;
let last = 0;
let clock = 0;
let sway = 0;
let visible = false;
let pace = null;
let labelled = null;
let touched = false;
let focused = null;
let whole = 9;
let spin = 0;
let spun = 0;
let roof = 70; // pixels at the top of the stage that the title and the buttons take
const view = { x: 0, y: 1.4, z: 0, yaw: 0.42, tilt: 0.2, far: 9 };
const wish = { ...view };
const pointers = new Map();
let act = null; // what the pointer does: { kind: "turn" | "pan" | "pinch" | "move", ... }

// --- shaders -------------------------------------------------------------------

// How far the racks of a row stand out of the floor. Rows that would hide the chosen rack sink into it.
const RISE = `
  ${BEND}
  uniform float rise[${MOST_ROWS}];
  float riseAt(float z) { return rise[int(clamp(0.5 - z / ${AISLE.toFixed(1)}, 0.0, ${(MOST_ROWS - 1).toFixed(1)}))]; }
`;

// What the fronts of servers and their bays are made of.
const PIECES = `
  const vec3 GREEN = vec3(0.08, 0.95, 0.30);
  const vec3 AMBER = vec3(1.0, 0.42, 0.04);
  const vec3 BLUE = vec3(0.03, 0.30, 0.95);

  float hash(float n) { return fract(sin(n * 91.3458) * 47453.5453); }
  float box(vec2 p, vec2 low, vec2 high, float soft) {
    vec2 inside = smoothstep(low - soft, low + soft, p) * (1.0 - smoothstep(high - soft, high + soft, p));
    return inside.x * inside.y;
  }
  // Lights of real servers flicker in short bursts, and more often the more there is to do.
  float flicker(float seed, float work) {
    float burst = step(hash(floor(time * 1.9 + seed * 5.0) + seed * 31.0), 0.30 + 0.70 * work);
    return burst * step(0.42, hash(floor(time * (8.0 + 7.0 * hash(seed))) + seed * 17.0));
  }
  // One small light and its shine. From afar it keeps about the size of a pixel, so it does not get lost.
  vec3 led(vec2 p, vec2 at, float size, vec3 color, float power, float soft) {
    float d = length(p - at);
    size = max(size, soft * 0.75);
    return color * power * (1.9 * (1.0 - smoothstep(size, size + soft, d)) + 0.30 * exp(-max(d - size, 0.0) * 9.0));
  }
`;

const SERVER_VERTEX = `
  ${RISE}
  attribute vec3 spot;
  attribute vec4 info;   // units, GPUs, disks (-1: unknown, -2: nothing but disks), number
  attribute vec4 busy;   // CPU, memory, heat (below zero: unknown), name
  attribute vec3 tint;
  attribute vec4 mark;   // lit up, off, alarm, moved by hand
  attribute vec4 field;  // where its bays lie: left, bottom, right, top (all zero without bays)
  attribute vec4 gpuA;
  attribute vec4 gpuB;
  attribute vec4 gpuC;
  attribute vec4 gpuD;
  uniform float side;
  varying vec2 vUv;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec4 vInfo;
  flat varying vec4 vBusy;
  flat varying vec3 vTint;
  flat varying vec4 vMark;
  flat varying vec4 vField;
  flat varying vec4 vGpuA;
  flat varying vec4 vGpuB;
  flat varying vec4 vGpuC;
  flat varying vec4 vGpuD;
  varying vec2 vPlace;
  void main() {
    float tall = info.x * ${UNIT.toFixed(4)} - 0.006;
    float up = riseAt(spot.z);
    vec3 place = vec3(position.x * ${FACE.toFixed(2)} + spot.x, (position.y * tall + spot.y) * up * side, position.z * ${BODY.toFixed(2)} + spot.z);
    vec3 at = bend(place);
    vUv = uv;
    vNormal = vec3(normal.x, normal.y * side, normal.z);
    vView = cameraPosition - at;
    vInfo = info;
    vBusy = busy;
    vTint = tint;
    vMark = mark;
    vField = field;
    vGpuA = gpuA;
    vGpuB = gpuB;
    vGpuC = gpuC;
    vGpuD = gpuD;
    vec4 seen = viewMatrix * vec4(at, 1.0);
    vPlace = vec2(place.y, -seen.z);
    gl_Position = up < 0.02 ? vec4(2.0) : projectionMatrix * seen;
  }
`;

const SERVER_FRAGMENT = `
  ${HEAD}
  uniform float side;
  uniform float away;
  uniform sampler2D labels;
  uniform vec2 cells;
  varying vec2 vUv;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec4 vInfo;
  flat varying vec4 vBusy;
  flat varying vec3 vTint;
  flat varying vec4 vMark;
  flat varying vec4 vField;
  flat varying vec4 vGpuA;
  flat varying vec4 vGpuB;
  flat varying vec4 vGpuC;
  flat varying vec4 vGpuD;
  varying vec2 vPlace;

  const vec3 CPU = vec3(0.0060, 0.4621, 0.3763);
  const vec3 MEMORY = vec3(0.3231, 0.2384, 0.9131);
  const vec3 GPU = vec3(0.8714, 0.1651, 0.0423);
  ${PIECES}
  float gpuUse(float index) {
    vec4 four = index < 4.0 ? vGpuA : index < 8.0 ? vGpuB : index < 12.0 ? vGpuC : vGpuD;
    float n = mod(index, 4.0);
    return n < 0.5 ? four.x : n < 1.5 ? four.y : n < 2.5 ? four.z : four.w;
  }
  // Holes of a front grille, 1 where light comes through. Far away the holes melt into their average.
  float grille(vec2 p, float size, float fine) {
    vec2 grid = vec2(1.0, 1.7320508);
    vec2 q = p / size + grid * 0.5;
    vec4 cell = floor(vec4(q, q - grid * 0.5) / grid.xyxy) + 0.5;
    vec4 off = vec4(q - cell.xy * grid, q - (cell.zw + 0.5) * grid);
    vec2 r = abs(dot(off.xy, off.xy) < dot(off.zw, off.zw) ? off.xy : off.zw);
    float d = max(dot(r, grid * 0.5), r.x);
    return mix(0.62, 1.0 - smoothstep(0.34, 0.42, d), fine);
  }
  // A row of small lights that shows a share. Below zero only the places of the lights are visible.
  vec3 meter(vec2 p, vec2 low, vec2 high, float part, vec3 color, float soft) {
    float along = (p.x - low.x) / (high.x - low.x);
    float gaps = smoothstep(0.06, 0.16, 0.5 - abs(fract(along * 12.0) - 0.5));
    float steps = mix(1.0, gaps, clamp(1.0 - soft * 6.0, 0.0, 1.0));
    float lit = part < 0.0 ? 0.0 : 1.0 - step(max(ceil(part * 12.0) / 12.0, 0.04), along);
    return color * box(p, low, high, soft) * steps * (0.07 + 1.25 * lit);
  }
  vec3 disks(vec2 p, vec2 low, vec2 high, float count, float number, float work, float soft, float fine) {
    if (p.x < low.x || p.x > high.x || p.y < low.y || p.y > high.y) return vec3(0.0);
    float wide = clamp((high.x - low.x) / max(count, 1.0), 0.25, 0.62);
    float index = floor((p.x - low.x) / wide);
    if ((index + 1.0) * wide > high.x - low.x + 0.01) return vec3(0.0);
    vec2 q = vec2(fract((p.x - low.x) / wide), (p.y - low.y) / (high.y - low.y));
    float body = box(q, vec2(0.08, 0.03), vec2(0.92, 0.97), soft / wide);
    if (index >= count) return vec3(0.010, 0.013, 0.021) * body * (0.6 + 0.4 * step(0.5, fract(q.y * 7.0)) * fine);
    vec3 color = vec3(0.030, 0.037, 0.055) * body * (0.7 + 0.6 * q.y);
    color += vec3(0.05, 0.06, 0.09) * box(q, vec2(0.22, 0.12), vec2(0.78, 0.66), soft / wide) * (0.4 + 0.6 * step(0.5, fract(q.y * 9.0)) * fine);
    // One light says that the disk is there, the other one that it works. Without power (work below zero) both are out.
    body *= step(0.0, work);
    float up = low.y + 0.83 * (high.y - low.y);
    vec2 spot = vec2(p.x - low.x - (index + 0.5) * wide, p.y);
    float size = min(0.055, wide * 0.13);
    color += led(spot, vec2(-0.17 * wide, up), size, BLUE, 0.55, soft) * body;
    color += led(spot, vec2(0.17 * wide, up), size, GREEN, 0.10 + 1.15 * flicker(index + number * 13.0, work), soft) * body;
    return color;
  }

  vec3 front(vec2 p, float tall, float soft, float fine) {
    float number = vInfo.w;
    float off = vMark.y;
    vec4 four = max(max(vGpuA, vGpuB), max(vGpuC, vGpuD));
    float work = clamp(max(vBusy.x, max(max(four.x, four.y), max(four.z, four.w))), 0.0, 1.0);
    vec3 color = vec3(0.012, 0.016, 0.026) * (0.75 + 0.5 * p.y / tall);
    float ear = 1.0 - box(p, vec2(0.60, -1.0), vec2(${(WIDE - 0.6).toFixed(2)}, tall + 1.0), soft);
    color += vec3(0.010, 0.013, 0.020) * ear;

    // Name, processor and memory along the top.
    float line = tall < 1.5 ? 0.5 : tall - 0.52;
    vec2 low = vec2(0.80, line - 0.36);
    vec2 high = vec2(5.48, line + 0.36);
    vec2 q = (p - low) / (high - low);
    if (q.x > 0.0 && q.x < 1.0 && q.y > 0.0 && q.y < 1.0) {
      vec2 cell = vec2(mod(vBusy.w, cells.x), floor(vBusy.w / cells.x));
      float ink = texture2D(labels, vec2((cell.x + q.x) / cells.x, 1.0 - (cell.y + 1.0 - q.y) / cells.y), -0.7).r;
      color += mix(vec3(0.62, 0.74, 0.92), vec3(0.16, 0.19, 0.24), off) * ink;
    }
    float right = ${(WIDE - 0.72).toFixed(2)};
    float gpus = vInfo.y;
    float drives = vInfo.z;
    bool flat_ = tall < 1.5;
    bool own = vField.z > 0.0; // its bays are drawn one by one, before this front
    bool only = drives < -1.5; // a box with nothing but disks
    bool split = flat_ && (drives > 0.0 || gpus > 0.0);
    float middle = split ? line + 0.20 : line;
    float thick = split ? 0.10 : 0.14;
    if (off < 0.5 && !only) {
      color += meter(p, vec2(right - 5.1, middle - thick), vec2(right - 2.7, middle + thick), vBusy.x, CPU, soft);
      color += meter(p, vec2(right - 2.4, middle - thick), vec2(right, middle + thick), vBusy.y, MEMORY, soft);
    }

    // What sits behind the front: GPUs, disks or only air.
    float ground = 0.14;
    float roof = flat_ ? middle - thick - 0.10 : tall - 1.0;
    float start = flat_ ? right - 5.1 : 0.72;
    bool within = p.x > start && p.x < right && p.y < roof;
    bool both = gpus > 0.0 && drives > 0.0 && tall > 2.5;
    if (gpus > 0.0) {
      float shelf = both ? 1.02 : ground;
      float count = min(gpus, ${MOST_GPUS.toFixed(1)});
      float wide = min(((own && !both ? vField.x - 0.12 : right) - start) / count, 2.52);
      float index = floor((p.x - start) / wide);
      if (within && p.y > shelf && index < count) {
        vec2 r = vec2(fract((p.x - start) / wide), (p.y - shelf) / (roof - shelf));
        float body = box(r, vec2(0.05, 0.03), vec2(0.95, 0.97), soft / wide);
        // -1: nobody uses it. -2: a job has it, but nobody measures how busy it is.
        float use = gpuUse(index);
        float level = use < -1.5 ? 1.0 : max(use, 0.0);
        float power = use < -1.5 ? 0.30 : 1.0;
        float holes = grille(p, 0.15, fine);
        float flow = 0.75 + 0.25 * sin(r.y * 9.0 - time * (2.0 + 5.0 * level) + index * 1.7 + number);
        float lit = (1.0 - smoothstep(level - 0.03, level + 0.03, r.y)) * step(0.005, level);
        vec3 lamp = mix(GPU, vec3(1.0, 0.34, 0.05), r.y * level);
        color += vec3(0.020, 0.024, 0.036) * body * (1.0 - holes * 0.6);
        color += lamp * body * holes * (0.045 + lit * power * flow * (0.42 + 0.36 * level)) * (1.0 - off);
        color += vec3(1.0, 0.62, 0.35) * body * (1.0 - smoothstep(0.0, 0.035, abs(r.y - level))) * step(0.01, use) * 0.9 * (1.0 - off);
        color += led(p, vec2(start + (index + 0.5) * wide, roof - 0.17), 0.055, GREEN, 0.25 + 0.9 * flicker(index * 3.1 + number * 11.0, level), soft) * body * (1.0 - off);
      }
    }
    if (drives > 0.0 && (gpus <= 0.0 || both)) {
      float top = own ? vField.w : tall > 2.5 ? 0.94 : roof;
      // Beside bays of its own are covers without disks, as many as fit.
      color += disks(p, own ? vField.zy : vec2(start, ground), vec2(right, top), own ? 0.0 : drives, number, off > 0.5 ? -1.0 : work, soft, fine) * (1.0 - 0.75 * off);
      if (!both && tall > 2.5 && within && p.y > max(vField.w + 0.12, 1.06)) color += CPU * grille(p, 0.2, fine) * (0.03 + 0.25 * max(vBusy.x, 0.0)) * (1.0 - off);
    } else if (gpus <= 0.0 && !only && within && p.y > ground) {
      // Disks unknown: a closed grille, lit from behind by the work of the processors.
      float flow = 0.7 + 0.3 * sin(p.x * 1.1 - time * (0.6 + 3.0 * max(vBusy.x, 0.0)) + number);
      color += vec3(0.016, 0.020, 0.030) + CPU * grille(p, 0.17, fine) * (0.03 + 0.42 * max(vBusy.x, 0.0) * flow) * (1.0 - off);
    }

    // The lights on the right ear, from the top: power, state, disks and network. Below them the button.
    float x = ${(WIDE - 0.33).toFixed(2)};
    float gap = flat_ ? 0.21 : 0.27;
    float first = flat_ ? 0.815 : tall - 0.30;
    float on = 1.0 - off;
    color += led(p, vec2(x, first), 0.06, GREEN, 0.8 * on, soft);
    color += led(p, vec2(x, first - gap), 0.06, vTint, mix(0.9, 1.4 * step(0.5, fract(time * 1.1 + number * 0.37)), vMark.z), soft);
    color += led(p, vec2(x, first - 2.0 * gap), 0.06, AMBER, on * (0.05 + 1.1 * flicker(number * 7.0 + 0.3, work)), soft);
    color += led(p, vec2(x, first - 3.0 * gap), 0.06, GREEN, on * (0.05 + 1.1 * flicker(number * 7.0 + 0.6, work)), soft);
    if (!flat_) {
      color += led(p, vec2(x, first - 4.0 * gap), 0.06, GREEN, on * (0.05 + 1.1 * flicker(number * 7.0 + 0.9, work)), soft);
      float button = abs(length(p - vec2(x, 0.33)) - 0.13);
      color += mix(vec3(0.05, 0.06, 0.08), GREEN * 0.55, on) * (1.0 - smoothstep(0.015, 0.03 + soft, button));
    }

    // The state: a bar of light on the left.
    float beat = 1.0 + vMark.z * 0.85 * sin(time * 3.4 + number);
    color += vTint * box(p, vec2(0.14, 0.16), vec2(0.34, tall - 0.16), soft) * 1.55 * beat * mix(1.0, 0.75, off);
    color += vTint * exp(-max(p.x - 0.34, 0.0) * 2.6) * 0.10 * beat;
    float pin = abs(p.x - 0.47) + abs(p.y - line);
    color += vec3(0.7, 0.85, 1.0) * (1.0 - smoothstep(0.12, 0.12 + soft * 2.0, pin)) * 1.2 * step(0.5, vMark.w);
    return color;
  }

  // Fans, whose rings show the heat, and the power supplies.
  vec3 back(vec2 p, float tall, float soft, float fine) {
    float off = vMark.y;
    vec3 color = vec3(0.010, 0.013, 0.021) * (0.75 + 0.5 * p.y / tall);
    float heat = clamp(vBusy.z, 0.0, 1.0);
    vec3 warm = mix(vec3(0.03, 0.28, 0.75), mix(vec3(0.95, 0.35, 0.05), vec3(1.0, 0.06, 0.04), smoothstep(0.6, 1.0, heat)), smoothstep(0.15, 0.6, heat));
    float rows = max(floor((tall - 0.1) / 1.9), 1.0);
    float size = (tall - 0.16) / rows;
    float room = ${(WIDE - 3.4).toFixed(2)};
    float columns = max(floor(room / size), 1.0);
    float wide = room / columns;
    vec2 q = vec2((p.x - 0.5) / wide, (p.y - 0.08) / size);
    if (q.x > 0.0 && q.x < columns && q.y > 0.0 && q.y < rows) {
      vec2 r = (fract(q) - 0.5) * vec2(wide, size);
      float d = length(r) / (min(wide, size) * 0.5);
      float turn = atan(r.y, r.x) + time * (1.0 - off) * (3.0 + 14.0 * max(vBusy.x, 0.15)) + floor(q.x) * 0.7;
      float blade = mix(0.5, smoothstep(0.2, 0.6, sin(turn * 5.0 + d * 2.6) * 0.5 + 0.5), fine);
      float ring = 1.0 - smoothstep(0.0, 0.05 + soft, abs(d - 0.90));
      color += vec3(0.022, 0.027, 0.040) * step(d, 0.88) * blade + vec3(0.04) * step(d, 0.26);
      color += warm * (ring * 0.65 + step(d, 0.88) * (1.0 - blade) * 0.20 * (0.4 + heat)) * (1.0 - 0.9 * off);
    }
    color += vec3(0.020, 0.024, 0.036) * box(p, vec2(${(WIDE - 2.6).toFixed(2)}, 0.14), vec2(${(WIDE - 0.6).toFixed(2)}, min(tall - 0.12, 1.7)), soft);
    color += vec3(0.06, 0.85, 0.35) * box(p, vec2(${(WIDE - 0.95).toFixed(2)}, 0.26), vec2(${(WIDE - 0.75).toFixed(2)}, 0.42), soft) * 1.3 * (1.0 - off);
    return color;
  }

  void main() {
    float tall = vInfo.x;
    vec2 p = clamp(vUv, 0.0, 1.0) * vec2(${WIDE.toFixed(2)}, tall);
    float soft = clamp(fwidth(p.y) * 0.8, 0.012, 0.4);
    float fine = clamp(1.4 - fwidth(p.x) * 9.0, 0.0, 1.0);
    float rim = pow(max(1.0 - abs(dot(normalize(vNormal), normalize(vView))), 0.0), 3.0);
    bool face = abs(vNormal.z) > 0.5;
    vec3 color;
    if (vNormal.z > 0.5) color = front(p, tall, soft, fine);
    else if (vNormal.z < -0.5) color = back(p, tall, soft, fine);
    else color = vec3(0.010, 0.014, 0.024) * (0.6 + 0.6 * vUv.y) + vTint * 0.05 * smoothstep(0.93, 1.0, vUv.x) + vec3(0.02, 0.04, 0.07) * rim;
    vec2 edge = min(p, vec2(${WIDE.toFixed(2)}, tall) - p);
    float border = min(edge.x, edge.y);
    if (face) {
      color *= smoothstep(0.0, 0.05 + soft, border);
      color += vec3(0.030, 0.042, 0.066) * (1.0 - smoothstep(0.02, 0.02 + soft, abs(border - 0.07)));
    }
    color += vec3(0.30, 0.62, 1.0) * vMark.x * (face ? 1.0 - smoothstep(0.05, 0.13 + soft, border) : 0.2) * (1.0 + 0.25 * sin(time * 4.0));
    if (side < 0.0) color *= 0.20 * exp(vPlace.x * 1.5);
    gl_FragColor = vec4(color * exp(-max(vPlace.y / away - 1.0, 0.0) * 0.55), 1.0);
  }
`;

// The bays for disks, where somebody tells how each disk is. Every bay is a small thing of its own in the front of its server.
// A switch has its sockets there instead, and a UPS the cells that show how full its battery is.
const BAY_LOOKS = ["ok", "warn", "failed", "rebuild", "spare", "empty", "unknown", "link", "socket", "lit"];

const BAY_VERTEX = `
  ${RISE}
  uniform float side;
  uniform float pixels;
  uniform float sharp;   // dots of the picture in one pixel of the page
  attribute vec3 spot;   // of the server
  attribute vec4 place;  // left, bottom, width and height, seen from that spot
  attribute vec3 look;   // state, number, work (below zero: without power)
  varying vec2 vAt;
  flat varying vec2 vSize;
  flat varying vec3 vLook;
  flat varying float vDots;
  flat varying float vGlow;
  varying vec2 vPlace;
  void main() {
    float up = riseAt(spot.z);
    vec2 middle = spot.xy + place.xy + place.zw * 0.5;
    // The size of a dot of the picture at this place, and of a pixel of the page. Eyes see pixels, but a halo is as wide as
    // its dots are, so the sizes below are counted in something between the two.
    float dot_ = -(viewMatrix * vec4(bend(vec3(middle.x, middle.y * up * side, spot.z)), 1.0)).z / pixels;
    float pixel = dot_ * sharp;
    float unit = sqrt(dot_ * pixel);
    // From afar a disk that needs somebody is drawn larger and a broken one brighter, so it does not get lost. Not where
    // one bay can be told from the next: there a healthy disk beside a broken one would look just as red.
    float lost = 1.0 - smoothstep(5.0, 18.0, place.z * place.w / (pixel * pixel));
    float least = look.x == 2.0 ? mix(1.7, 5.0, lost) : look.x == 1.0 || look.x == 3.0 ? mix(1.7, 3.0, lost) : 0.0;
    vec2 size = max(place.zw, vec2(least * unit));
    // A halo is as strong as all light of its bay together, and a long bay has much of that by itself.
    vGlow = 1.0 + mix(18.0, 40.0, lost) * unit / max(size.x, size.y);
    vec2 at = middle + (position.xy - 0.5) * size;
    vec4 seen = viewMatrix * vec4(bend(vec3(at.x, at.y * up * side, spot.z)), 1.0);
    vAt = position.xy;
    vSize = size / ${UNIT.toFixed(4)};
    vLook = look;
    vDots = min(size.x, size.y) / dot_;
    vPlace = vec2(at.y * up * side, -seen.z);
    // A little closer to the camera than the front, which would shine through otherwise.
    gl_Position = up < 0.02 ? vec4(2.0) : projectionMatrix * vec4(seen.xyz * (least > 0.0 ? 0.9985 : 0.999), 1.0);
  }
`;

const BAY_FRAGMENT = `
  ${HEAD}
  uniform float side;
  uniform float away;
  varying vec2 vAt;
  flat varying vec2 vSize;
  flat varying vec3 vLook;
  flat varying float vDots;
  flat varying float vGlow;
  varying vec2 vPlace;

  const vec3 RED = vec3(1.0, 0.004, 0.003);
  ${PIECES}
  void main() {
    float state = vLook.x;
    float on = step(0.0, vLook.z);
    // Carriers of 3.5 inch lie, those of 2.5 inch stand. Lying ones have their lights on the right, the others on top.
    bool lies = vSize.x > vSize.y * 1.7;
    vec2 q = lies ? vAt.yx : vAt;
    vec2 size = lies ? vSize.yx : vSize;
    vec2 p = q * size;
    float soft = clamp(max(fwidth(p.x), fwidth(p.y)) * 0.8, 0.012, 0.4);
    float fine = clamp(1.4 - fwidth(vAt.x * vSize.x) * 9.0, 0.0, 1.0);
    vec2 edge = min(p, size - p);
    float body = smoothstep(0.0, 0.03 + soft * 0.5, min(edge.x, edge.y));
    float ribs = mix(0.7, 0.4 + 0.6 * step(0.5, fract(q.y * (lies ? 14.0 : 9.0))), fine);
    float panel = box(q, vec2(0.20, 0.10), vec2(0.80, lies ? 0.78 : 0.66), soft / size.x);
    vec3 metal = (vec3(0.030, 0.037, 0.055) * (0.7 + 0.6 * vAt.y) + vec3(0.05, 0.06, 0.09) * panel * ribs) * body;
    vec2 up = lies ? vec2(0.5 * size.x, size.y - 0.18) : vec2(0.33 * size.x, 0.83 * size.y);
    vec2 low = lies ? up - vec2(0.0, 0.26) : vec2(0.67 * size.x, 0.83 * size.y);
    float lamp = min(0.055, size.x * 0.13);
    vec3 color;
    if (state < 0.5) {
      // One light says that the disk is there, the other one that it works. From afar the lights of many disks would melt
      // into a glow that hides the broken one, so they get darker.
      color = metal * mix(0.25, 1.0, on);
      color += (led(p, low, lamp, BLUE, 0.55, soft) + led(p, up, lamp, GREEN, 0.10 + 1.15 * flicker(vLook.y, vLook.z), soft)) * body * on * mix(0.3, 1.0, smoothstep(2.0, 10.0, vDots));
    } else if (state < 1.5) {
      color = (metal * 0.6 + AMBER * (0.10 + 0.22 * panel * ribs) * body + led(p, up, lamp * 1.3, AMBER, 1.3, soft) * body) * mix(0.3, 1.0, on);
    } else if (state < 2.5) {
      // Broken: all of it glows, and the smaller it is on the screen the brighter.
      color = RED * (0.45 + 0.9 * panel * ribs) * vGlow + led(p, up, lamp * 1.3, vec3(1.0, 0.16, 0.10), 1.6 * max(2.0 - vGlow, 0.0), soft);
      color *= body * mix(0.4, 0.80 + 0.20 * sin(time * 3.4), on);
    } else if (state < 3.5) {
      float blink = 0.35 + 0.65 * smoothstep(-0.3, 0.3, sin(time * 5.0));
      color = (metal * 0.6 + BLUE * (0.14 + 0.45 * panel * ribs * blink) * body + led(p, up, lamp * 1.3, BLUE, 1.6 * blink, soft) * body) * mix(0.3, 1.0, on);
    } else if (state < 4.5) {
      color = metal * mix(0.25, 0.65, on) + led(p, low, lamp, BLUE, 0.16, soft) * body * on;
    } else if (state < 5.5) {
      // A hole: dark, with a little light on its lower edge.
      color = vec3(0.0010, 0.0014, 0.0026) + vec3(0.010, 0.014, 0.024) * (1.0 - smoothstep(0.0, 0.04 + soft, min(edge.x, edge.y))) * (1.0 - 0.7 * vAt.y);
    } else if (state < 6.5) {
      color = vec3(0.045, 0.047, 0.052) * (0.7 + 0.5 * vAt.y + 0.5 * panel * ribs) * body * mix(0.25, 1.0, on);
    } else if (state < 8.5) {
      // A socket: a rim of metal around a dark hole. With a cable in it a green light says so, and it flickers with what goes through.
      vec2 at = vAt * vSize;
      vec2 wall = min(at, vSize - at);
      float hole = smoothstep(0.02, 0.02 + soft, min(wall.x, wall.y));
      color = vec3(0.050, 0.060, 0.085) * (1.0 - hole) + vec3(0.002, 0.003, 0.005) * hole;
      if (state < 7.5) {
        float shine = box(vAt, vec2(0.16, 0.60), vec2(0.84, 0.90), 0.05);
        color += GREEN * (shine * (0.55 + 0.75 * flicker(vLook.y, 0.45)) + 0.10 * hole) * on * mix(0.45, 1.0, smoothstep(1.5, 7.0, vDots));
      }
    } else {
      color = GREEN * (0.22 + 0.45 * smoothstep(0.0, 0.10 + soft, min(edge.x, edge.y))) * body * mix(0.12, 1.0, on);
    }
    if (side < 0.0) color *= 0.20 * exp(vPlace.x * 1.5);
    gl_FragColor = vec4(color * exp(-max(vPlace.y / away - 1.0, 0.0) * 0.55), 1.0);
  }
`;

const FRAME_VERTEX = `
  ${RISE}
  attribute vec2 part;   // moves up with the height of the rack, kind
  attribute vec3 place;  // x, z, height
  attribute vec3 tint;
  attribute vec3 state;  // work, power (below zero: unknown), lit up
  uniform float side;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec3 vTint;
  flat varying vec3 vState;
  varying vec4 vPart;
  varying float vFar;
  void main() {
    float up = riseAt(place.y);
    float high = (position.y + part.x * place.z) * up * side;
    vec3 at = bend(vec3(position.x + place.x, high, position.z + place.y));
    vNormal = vec3(normal.x, normal.y * side, normal.z);
    vView = cameraPosition - at;
    vTint = tint;
    vState = state;
    vPart = vec4(position.x, abs(high), part.y, place.z);
    vec4 seen = viewMatrix * vec4(at, 1.0);
    vFar = -seen.z;
    gl_Position = up < 0.02 ? vec4(2.0) : projectionMatrix * seen;
  }
`;

const FRAME_FRAGMENT = `
  ${HEAD}
  uniform float side;
  uniform float away;
  varying vec3 vNormal;
  varying vec3 vView;
  flat varying vec3 vTint;
  flat varying vec3 vState;
  varying vec4 vPart;
  varying float vFar;
  void main() {
    float rim = pow(max(1.0 - abs(dot(normalize(vNormal), normalize(vView))), 0.0), 3.0);
    vec3 color = vec3(0.012, 0.017, 0.028) * (0.55 + 0.45 * abs(vNormal.z) + 0.5 * max(vNormal.y, 0.0)) + vec3(0.02, 0.05, 0.09) * rim;
    if (vPart.z > 1.5) {
      // Power strip at the back: how much of its capacity is in use.
      float up = clamp((vPart.y - ${FOOT.toFixed(2)}) / vPart.w, 0.0, 1.0);
      float slot = step(0.5, fract(vPart.y * 9.0));
      float lit = vState.y < 0.0 ? 0.0 : 1.0 - step(vState.y, up);
      vec3 lamp = mix(vec3(0.05, 0.70, 0.35), vec3(1.0, 0.16, 0.06), smoothstep(0.55, 0.95, vState.y));
      color = vec3(0.014, 0.018, 0.028) + lamp * slot * lit * 1.1;
    } else if (vPart.z > 0.5) {
      float rise = fract(vPart.y * 0.55 - time * (0.10 + 0.40 * vState.x) + vPart.x);
      float pulse = smoothstep(0.0, 0.04, rise) * smoothstep(0.45, 0.04, rise);
      color = vTint * (0.40 + 1.5 * pulse + 1.0 * vState.z);
    }
    if (side < 0.0) color *= 0.20 * exp(-vPart.y * 1.5);
    gl_FragColor = vec4(color * exp(-max(vFar / away - 1.0, 0.0) * 0.55), 1.0);
  }
`;

// The panels on both sides of a rack, with the logo of the maker cut into them.
const PANEL_VERTEX = `
  ${RISE}
  attribute vec3 place;
  attribute vec3 tint;
  attribute vec3 state;
  uniform float side;
  varying vec3 vSpot;    // from the left, as somebody beside the rack sees it, from the lower end, and the whole height
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vFar;
  varying float vBack;
  flat varying float vWork;
  flat varying vec4 vTint;
  void main() {
    float up = riseAt(place.y);
    float tall = ${FOOT.toFixed(2)} + place.z;
    vec3 at = bend(vec3(position.x + place.x, (0.02 + position.y * tall) * up * side, position.z + place.y));
    vBack = -position.z / ${DEEP.toFixed(1)};
    vSpot = vec3(uv.x * ${PANEL.toFixed(2)}, position.y * tall, tall);
    vNormal = normal;
    vView = cameraPosition - at;
    vTint = vec4(tint, state.z);
    vWork = state.x;
    vec4 seen = viewMatrix * vec4(at, 1.0);
    vFar = -seen.z;
    gl_Position = up < 0.02 ? vec4(2.0) : projectionMatrix * seen;
  }
`;

const PANEL_FRAGMENT = `
  ${HEAD}
  uniform float side;
  uniform float away;
  uniform sampler2D logo;
  uniform vec2 cut;      // width and height of the picture of the logo on the panel
  varying vec3 vSpot;
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vFar;
  varying float vBack;
  flat varying float vWork;
  flat varying vec4 vTint;
  // A line pressed into the metal: dark, with a light edge below or behind it.
  float line(float at, float soft) { return 1.0 - smoothstep(0.004, 0.004 + soft, abs(at)); }
  void main() {
    vec3 color = vec3(0.005, 0.007, 0.012);
    vec3 eye = normalize(vView);
    if (dot(vNormal, eye) > 0.0) {
      vec2 size = vec2(${PANEL.toFixed(2)}, vSpot.z);
      vec2 soft = fwidth(vSpot.xy) * 1.5 + 0.0005;
      vec2 edge = min(vSpot.xy, size - vSpot.xy);
      float high = vSpot.y / size.y;
      // Dark metal. A broad light wanders over it while the viewer moves.
      float bounce = reflect(-eye, vNormal).z * 1.3 + (high - 0.5) * 0.9 + (vSpot.x / size.x - 0.5) * 0.6;
      color = vec3(0.007, 0.010, 0.017) * (0.7 + 0.8 * high) + vec3(0.016, 0.030, 0.056) * exp(-bounce * bounce * 9.0);
      color += mix(vec3(0.0, 0.012, 0.034), vec3(0.040, 0.010, 0.001), vBack) * exp(-7.0 * min(vBack, 1.0 - vBack)) * (1.1 - high);
      // The frame around it, the seam between its two halves and the slits for the air.
      float seam = vSpot.y - size.y * 0.40;
      float frame = min(edge.x, edge.y) - 0.045;
      float soften = max(soft.x, soft.y);
      color *= 1.0 - 0.75 * max(line(frame, soften), line(seam, soft.y) * step(0.0, frame));
      color += vec3(0.05, 0.075, 0.11) * max(line(frame + 0.009, soften), line(seam + 0.009, soft.y) * step(0.0, frame)) * 0.55;
      // A light in the colour of the rack runs along the frame.
      vec2 middle = (vSpot.xy - size * 0.5) / size;
      float run = fract(atan(middle.x, middle.y) / 6.2832 - time * 0.07);
      color += vTint.rgb * line(frame, soften) * (0.12 + 0.9 * vTint.a + 1.3 * smoothstep(0.80, 0.99, run) * smoothstep(1.0, 0.99, run));
      // The more the servers work, the more of their warm light comes through the slits.
      float slit = vSpot.y / 0.036;
      float vents = smoothstep(0.20, 0.32, abs(fract(slit) - 0.5)) * step(abs(vSpot.x - size.x * 0.5), size.x * 0.34) * step(3.0, slit) * step(vSpot.y, size.y * 0.40 - 0.09);
      vec3 inside = vec3(0.20, 0.055, 0.009) * vWork * (0.55 + 0.45 * sin(vSpot.x * 9.0 + floor(slit) * 1.7 + time * (0.4 + 1.2 * vWork)) * sin(floor(slit) * 2.3 - time * 0.7));
      color = mix(color, inside + 0.001, vents * clamp(1.4 - soft.y * 40.0, 0.0, 1.0));

      vec2 at = (vSpot.xy - size * vec2(0.5, 0.70)) / cut + 0.5;
      vec4 ink = texture2D(logo, at);
      float halo = texture2D(logo, at, 4.0).a;
      float carved = texture2D(logo, at + vec2(0.0, 0.007)).a - texture2D(logo, at - vec2(0.0, 0.007)).a;
      vec3 paint = pow(ink.rgb / max(ink.a, 0.01), vec3(2.2));
      // The dark end of its red would be lost on dark metal, so there is a little light behind it.
      paint = paint * 1.25 + sqrt(paint) * 0.22;
      float band = at.x + at.y * 0.2 - fract(time * 0.09 + vTint.x) * 4.0 + 0.6;
      color = mix(color, paint * (1.0 + 1.6 * exp(-band * band * 90.0)), ink.a);
      color += vec3(0.42, 0.012, 0.006) * halo * halo * (1.0 - ink.a) * 0.30;
      color += vec3(0.30, 0.32, 0.38) * max(carved, 0.0) * 0.35;
      color *= 1.0 - 0.55 * max(-carved, 0.0);
    }
    if (side < 0.0) color *= 0.20 * exp(-vSpot.y * 1.5);
    gl_FragColor = vec4(color * exp(-max(vFar / away - 1.0, 0.0) * 0.55), 1.0);
  }
`;

// The empty units of a rack, with their numbers.
const SLOT_VERTEX = `
  ${RISE}
  attribute vec3 place;
  varying vec2 vSpot;
  varying float vFar;
  void main() {
    vSpot = vec2(position.x, position.y * place.z);
    float up = riseAt(place.y);
    vec4 seen = viewMatrix * vec4(bend(vec3(position.x + place.x, (${FOOT.toFixed(2)} + vSpot.y) * up, place.y - 0.07)), 1.0);
    vFar = -seen.z;
    gl_Position = up < 0.02 ? vec4(2.0) : projectionMatrix * seen;
  }
`;

const SLOT_FRAGMENT = `
  ${HEAD}
  uniform float editing;
  uniform float away;
  uniform sampler2D numbers;
  varying vec2 vSpot;
  varying float vFar;
  void main() {
    float unit = max(vSpot.y, 0.0) / ${UNIT.toFixed(4)};
    float index = floor(unit);
    float inside = fract(unit);
    float soft = clamp(fwidth(unit), 0.02, 0.6);
    float gap = 1.0 - smoothstep(0.03, 0.03 + soft, min(inside, 1.0 - inside));
    float across = vSpot.x / ${FACE.toFixed(2)} + 0.5;
    vec3 color = vec3(0.0055, 0.0078, 0.0135) * (0.8 + 0.4 * inside);
    float holes = smoothstep(0.30, 0.40, abs(fract(across * 46.0) - 0.5)) * step(0.28, inside) * step(inside, 0.72);
    color *= 1.0 - 0.35 * holes * clamp(1.3 - soft * 5.0, 0.0, 1.0);
    color += vec3(0.010, 0.030, 0.052) * gap * (0.5 + 2.6 * editing);
    float cell = across * ${(WIDE / 1.5).toFixed(2)} - 0.12;
    if (gl_FrontFacing && cell > 0.0 && cell < 1.0) {
      float ink = texture2D(numbers, vec2(cell, (index + inside) / 64.0), -0.5).r;
      color += vec3(0.10, 0.22, 0.36) * ink * (0.45 + 0.9 * editing + 0.35 * step(mod(index + 1.0, 5.0), 0.5));
    }
    gl_FragColor = vec4(color * exp(-max(vFar / away - 1.0, 0.0) * 0.55), 1.0);
  }
`;

const PAD_VERTEX = `
  ${RISE}
  attribute vec3 place;
  attribute vec3 tint;
  attribute vec3 state;
  varying vec2 vSpot;
  flat varying vec3 vTint;
  flat varying vec3 vState;
  void main() {
    vSpot = position.xz;
    vTint = tint * riseAt(place.y);
    vState = vec3(state.x, state.y, riseAt(place.y));
    gl_Position = projectionMatrix * viewMatrix * vec4(bend(vec3(position.x + place.x, 0.008, position.z + place.y)), 1.0);
  }
`;

// Light on the floor: cool in front of a rack, warm behind it, and its edge in the color of its state.
const PAD_FRAGMENT = `
  ${HEAD}
  varying vec2 vSpot;
  flat varying vec3 vTint;
  flat varying vec3 vState;
  void main() {
    vec2 beside = vec2(abs(vSpot.x) - 0.5, max(vSpot.y, -${DEEP.toFixed(1)} - vSpot.y));
    float edge = max(beside.x, beside.y);
    float d = length(max(beside, 0.0));
    float line = 1.0 - smoothstep(0.012, 0.012 + fwidth(edge) * 1.5, abs(edge));
    vec3 color = vTint * (line * 0.75 + 0.13 * exp(-d * 5.0) * step(0.0, edge));
    vec2 tile = fract(vSpot / ${TILE.toFixed(1)});
    float holes = smoothstep(0.26, 0.16, length(fract(tile * 6.0) - 0.5)) * step(abs(tile.x - 0.5), 0.42) * step(abs(tile.y - 0.5), 0.42);
    color += vec3(0.02, 0.24, 0.62) * step(0.0, vSpot.y) * step(abs(vSpot.x), 0.5) * step(vSpot.y, 0.5) * (0.06 + 0.42 * holes);
    color += mix(vec3(0.02, 0.18, 0.5), vec3(0.75, 0.16, 0.03), step(vSpot.y, 0.0)) * exp(-d * 3.2) * step(0.0, edge) * (0.05 + 0.24 * vState.x);
    gl_FragColor = vec4(color * vState.z, 1.0);
  }
`;

// Air: cool from the floor into the front, warm out of the back.
const AIR_VERTEX = `
  ${HEAD}
  ${RISE}
  uniform float pixels;
  attribute vec4 seed;
  attribute vec3 place;
  attribute vec2 state;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    bool warm = seed.w > 0.55;
    float t = fract(seed.y + time * (0.05 + 0.13 * state.x) * (0.7 + seed.x * 0.6));
    float high = ${FOOT.toFixed(2)} + seed.x * place.z;
    vec3 cool = vec3((seed.z - 0.5) * 0.9, high * (1.0 - (1.0 - t) * (1.0 - t)), 0.55 * (1.0 - t * t) + 0.02);
    vec3 hot = vec3((seed.z - 0.5) * 0.9, high + t * t * 0.9, -${DEEP.toFixed(1)} - t * 0.9);
    vec4 seen = viewMatrix * vec4(bend((warm ? hot : cool) + vec3(place.x, 0.0, place.y)), 1.0);
    vTint = warm ? mix(vec3(0.10, 0.30, 0.9), vec3(1.0, 0.20, 0.03), state.y) : vec3(0.04, 0.42, 0.95);
    vLight = sin(t * 3.1416) * (0.25 + 0.5 * state.x) * riseAt(place.y);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * (0.018 + seed.x * 0.022) / -seen.z;
  }
`;

const DUST_VERTEX = `
  ${HEAD}
  uniform float pixels;
  uniform float deep;
  attribute vec4 seed;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float up = fract(seed.y + time * (0.008 + seed.w * 0.014));
    vec4 seen = viewMatrix * vec4((seed.x - 0.5) * 26.0, up * 6.0, (seed.z - 0.5) * 18.0, 1.0);
    vTint = mix(vec3(0.10, 0.55, 0.95), vec3(0.20, 0.40, 1.0), seed.w);
    vLight = 0.4 * sin(up * 3.1416) * (1.0 - deep);
    gl_Position = projectionMatrix * seen;
    gl_PointSize = pixels * (0.018 + seed.w * 0.03) / -seen.z;
  }
`;

// The place where a dragged server would go.
const GHOST_VERTEX = `
  uniform vec4 seat;  // x, bottom, z, units
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * viewMatrix * vec4(position.x * ${FACE.toFixed(2)} + seat.x, position.y * seat.w * ${UNIT.toFixed(4)} + seat.y, seat.z + 0.012, 1.0);
  }
`;

const GHOST_FRAGMENT = `
  ${HEAD}
  uniform vec4 seat;
  uniform vec3 tint;
  varying vec2 vUv;
  void main() {
    vec2 p = vUv * vec2(${WIDE.toFixed(2)}, seat.w);
    vec2 edge = min(p, vec2(${WIDE.toFixed(2)}, seat.w) - p);
    float border = 1.0 - smoothstep(0.10, 0.16, min(edge.x, edge.y));
    float stripes = smoothstep(0.42, 0.5, abs(fract((p.x + p.y) * 0.7 - time * 0.9) - 0.5));
    gl_FragColor = vec4(tint * (border * 2.2 + 0.20 + 0.35 * stripes), 1.0);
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

function copies(shape, names) {
  const geometry = new THREE.InstancedBufferGeometry();
  geometry.index = shape.index;
  names.forEach((name) => geometry.setAttribute(name, shape.attributes[name]));
  geometry.instanceCount = 0;
  return geometry;
}

// Posts, foot and roof of a rack in one piece. A height is [value, 1] when it moves up with the height of the rack.
function rackShape() {
  const [corners, normals, kinds, index] = [[], [], [], []];
  const block = (x, z, wide, deep, [low, lowRise], [high, highRise], kind = 0) => {
    const shape = new THREE.BoxGeometry(wide, 1, deep);
    const first = corners.length / 3;
    const { position, normal } = shape.attributes;
    for (let i = 0; i < position.count; i += 1) {
      const top = position.getY(i) > 0;
      corners.push(position.getX(i) + x, top ? high : low, position.getZ(i) + z);
      normals.push(normal.getX(i), normal.getY(i), normal.getZ(i));
      kinds.push(top ? highRise : lowRise, kind);
    }
    shape.index.array.forEach((value) => index.push(first + value));
  };
  const roof = [FOOT + 0.02, 1];
  [-1, 1].forEach((sign) => {
    block(sign * 0.465, -0.045, 0.07, 0.07, [0, 0], roof);
    block(sign * 0.465, -DEEP + 0.035, 0.07, 0.07, [0, 0], roof);
    block(sign * 0.492, -DEEP / 2, 0.014, DEEP - 0.1, [FOOT - 0.05, 0], [FOOT, 0]);
    block(sign * 0.492, -DEEP / 2, 0.014, DEEP - 0.1, [FOOT - 0.03, 1], roof);
    block(sign * 0.476, -0.004, 0.014, 0.014, [FOOT, 0], [FOOT, 1], 1);
    block(sign * 0.4, -DEEP + 0.06, 0.05, 0.05, [FOOT + 0.05, 0], [FOOT - 0.05, 1], 2);
  });
  block(0, -DEEP / 2, 1, DEEP, [0, 0], [FOOT - 0.02, 0]);
  block(0, -DEEP / 2, 1, DEEP, roof, [FOOT + 0.1, 1]);
  block(0, 0.002, 0.94, 0.012, [FOOT + 0.045, 1], [FOOT + 0.062, 1], 1);
  const geometry = new THREE.BufferGeometry();
  geometry.setIndex(index);
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(corners, 3));
  geometry.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
  geometry.setAttribute("part", new THREE.Float32BufferAttribute(kinds, 2));
  return geometry;
}

// One panel on each side. The left end of its picture is the left end for somebody who stands beside the rack.
function panelShape() {
  const [corners, normals, uvs, index] = [[], [], [], []];
  [1, -1].forEach((sign) => {
    const first = corners.length / 3;
    [[0, 0], [1, 0], [1, 1], [0, 1]].forEach(([across, up]) => {
      corners.push(sign * SIDE, up, -DEEP / 2 + sign * (0.5 - across) * PANEL);
      normals.push(sign, 0, 0);
      uvs.push(across, up);
    });
    index.push(first, first + 1, first + 2, first, first + 2, first + 3);
  });
  const geometry = new THREE.BufferGeometry();
  geometry.setIndex(index);
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(corners, 3));
  geometry.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
  geometry.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
  return geometry;
}

// The panels stay plain until the logo is there. Around it is room for its light.
function cutLogo(uniforms) {
  const [wide, tall] = [1024, 384];
  const canvas = document.createElement("canvas");
  Object.assign(canvas, { width: wide, height: tall });
  const texture = new THREE.CanvasTexture(canvas);
  texture.anisotropy = Math.min(renderer.capabilities.getMaxAnisotropy(), 16);
  texture.premultiplyAlpha = true;
  const scale = 860 / LOGO.wide;
  uniforms.logo.value = texture;
  uniforms.cut.value.set(wide, tall).multiplyScalar(LOGO.size / 860);
  const image = new Image();
  image.addEventListener("load", () => {
    canvas.getContext("2d").drawImage(image, LOGO.left, LOGO.top, LOGO.wide, LOGO.tall, (wide - 860) / 2, (tall - LOGO.tall * scale) / 2, 860, LOGO.tall * scale);
    texture.needsUpdate = true;
    redraw();
  });
  image.src = LOGO.file;
}

const LETTERS = '"Segoe UI", "Noto Sans KR", "Malgun Gothic", system-ui, sans-serif';

function picture(width, height, paintOn) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#000";
  pen.fillRect(0, 0, width, height);
  pen.fillStyle = "#fff";
  pen.textBaseline = "middle";
  paintOn(pen);
  const texture = new THREE.CanvasTexture(canvas);
  texture.anisotropy = Math.min(renderer.capabilities.getMaxAnisotropy(), 8);
  return texture;
}

function paintNumbers() {
  return picture(64, 64 * 48, (pen) => {
    pen.font = `600 34px ${LETTERS}`;
    pen.textAlign = "center";
    for (let unit = 1; unit <= 64; unit += 1) pen.fillText(String(unit), 32, 64 * 48 - (unit - 0.46) * 48);
  });
}

// The names of all servers in one picture. Very many names get smaller letters.
function paintNames(names) {
  const small = names.length > 576;
  const [wide, tall] = small ? [208, 32] : [416, 64];
  const columns = small ? 19 : names.length > 128 ? 9 : 4;
  const rows = Math.min(Math.max(Math.ceil(names.length / columns), 1), 4096 / tall);
  const texture = picture(columns * wide, rows * tall, (pen) => {
    names.forEach((name, index) => {
      const text = name.length > LONGEST_NAME ? `${name.slice(0, LONGEST_NAME - 1)}…` : name;
      const size = tall * 0.8;
      pen.font = `700 ${size}px ${LETTERS}`;
      pen.font = `700 ${size * Math.min(1, (wide - tall * 0.3) / pen.measureText(text).width)}px ${LETTERS}`;
      pen.fillText(text, (index % columns) * wide + 2, (Math.floor(index / columns) + 0.54) * tall);
    });
  });
  return { texture, cells: new THREE.Vector2(columns, rows) };
}

function build() {
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(34, 1, 0.05, 300);
  parts.sky = add(new THREE.PlaneGeometry(2, 2), material(FULL_VERTEX, SKY_FRAGMENT, { yaw: { value: 0 } }, { depthTest: false, depthWrite: false }), -10);
  space = new Space(add, material, shared);

  parts.servers = copies(new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, -0.5), ["position", "normal", "uv"]);
  parts.names = { labels: { value: null }, cells: { value: new THREE.Vector2(1, 1) } };
  // Everything that stands on the floor is there twice: the second one is what the floor mirrors.
  parts.mirrored = [add(parts.servers, material(SERVER_VERTEX, SERVER_FRAGMENT, { ...parts.names, side: { value: -1 } }, { side: THREE.BackSide }), 0)];
  add(parts.servers, material(SERVER_VERTEX, SERVER_FRAGMENT, { ...parts.names, side: { value: 1 } }), 3);

  // The bays are drawn before the servers, so what they cover does not have to be drawn.
  parts.bays = copies(new THREE.PlaneGeometry(1, 1).translate(0.5, 0.5, 0), ["position"]);
  parts.mirrored.push(add(parts.bays, material(BAY_VERTEX, BAY_FRAGMENT, { side: { value: -1 } }, { side: THREE.BackSide }), -1));
  parts.disks = add(parts.bays, material(BAY_VERTEX, BAY_FRAGMENT, { side: { value: 1 } }), 2);

  parts.frames = copies(rackShape(), ["position", "normal", "part"]);
  parts.mirrored.push(add(parts.frames, material(FRAME_VERTEX, FRAME_FRAGMENT, { side: { value: -1 } }, { side: THREE.BackSide }), 0));
  add(parts.frames, material(FRAME_VERTEX, FRAME_FRAGMENT, { side: { value: 1 } }), 3);

  parts.panels = copies(panelShape(), ["position", "normal", "uv"]);
  const logo = { logo: { value: null }, cut: { value: new THREE.Vector2(1, 1) } };
  cutLogo(logo);
  parts.mirrored.push(add(parts.panels, material(PANEL_VERTEX, PANEL_FRAGMENT, { ...logo, side: { value: -1 } }, { side: THREE.DoubleSide }), 0));
  // They are drawn before the servers, because they hide most of what is behind them.
  add(parts.panels, material(PANEL_VERTEX, PANEL_FRAGMENT, { ...logo, side: { value: 1 } }, { side: THREE.DoubleSide }), 2.5);

  parts.slots = copies(new THREE.PlaneGeometry(FACE + 0.02, 1).translate(0, 0.5, 0), ["position"]);
  add(parts.slots, material(SLOT_VERTEX, SLOT_FRAGMENT, { numbers: { value: paintNumbers() } }, { side: THREE.DoubleSide }), 3);

  parts.pads = copies(new THREE.PlaneGeometry(5, DEEP + 4, 10, 11).rotateX(-Math.PI / 2).translate(0, 0, -DEEP / 2), ["position"]);
  add(parts.pads, material(PAD_VERTEX, PAD_FRAGMENT, {}, LIGHT), 2);

  parts.air = add(points({}, 1), material(AIR_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  add(points({ seed: random(320, 4) }, 320), material(DUST_VERTEX, POINT_FRAGMENT, {}, LIGHT), 6, THREE.Points);
  parts.ghosts = [];
}

function hideGhosts() {
  parts.ghosts.forEach((ghost) => { ghost.visible = false; });
}

function showGhost(number, seat, units, color) {
  const ghost = parts.ghosts[number] ||= add(new THREE.PlaneGeometry(1, 1).translate(0, 0.5, 0), material(GHOST_VERTEX, GHOST_FRAGMENT, { seat: { value: new THREE.Vector4() }, tint: { value: new THREE.Color() } }, LIGHT), 7);
  const spot = spots.get(seat.rack);
  ghost.visible = true;
  ghost.material.uniforms.seat.value.set(spot.x, bottom(seat.start_u), spot.z, units);
  ghost.material.uniforms.tint.value.set(color);
}

// --- what is shown --------------------------------------------------------------

const bottom = (start) => FOOT + (start - 1) * UNIT;
const snap = (value) => Math.round(value / TILE) * TILE;
const share = (value) => (Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : -1);

// A few racks stand apart. Many of them, or a narrow screen, bring them side by side.
const stepFor = (racks) => (racks.length <= 6 && camera.aspect > 0.9 ? 1.5 : 1);

// Rows of racks that all look the same way.
function arrange(racks) {
  step = stepFor(racks);
  const perRow = racks.length <= ROW_LENGTH ? racks.length : Math.min(Math.max(Math.ceil(Math.sqrt(racks.length * 3.2)), ROW_LENGTH), 24);
  spots = new Map();
  racks.forEach((rack, index) => {
    const row = Math.floor(index / perRow);
    const inRow = Math.min(perRow, racks.length - row * perRow);
    spots.set(rack.id, { x: (index % perRow) * step - snap(((inRow - 1) * step) / 2), z: -row * AISLE, row, tall: rack.units * UNIT });
  });
  const all = [...spots.values()];
  const [left, right] = [Math.min(...all.map((spot) => spot.x)), Math.max(...all.map((spot) => spot.x))];
  const far = Math.min(...all.map((spot) => spot.z));
  extent = { x: (left + right) / 2, z: (far - DEEP) / 2, wide: right - left + 1, deep: DEEP - far, tall: Math.max(...all.map((spot) => spot.tall)) + FOOT + 0.1 };
  space.fit(extent);
}

function seatOf(server) {
  const spot = spots.get(server.rack);
  return spot ? [spot.x, bottom(server.start_u), spot.z] : [0, -50, 0];
}

// Where the bays of a server lie in its front: left, bottom, right and top in rack units, and where the last one ends. A box
// that is nothing but disks has them everywhere below its name. In a server they take the place of the disks that are
// drawn otherwise.
function fieldOf({ units, gpus, bays }) {
  if (!bays?.places.length) return [0, 0, 0, 0, 0];
  const low = units < 1.5;
  const [left, ground, right] = [low ? WIDE - 5.82 : 0.72, 0.14, WIDE - 0.72];
  if (bays.whole) return [left, ground, right, low ? 0.86 : units - 0.96, right];
  // Beside the GPUs of a low server, below those of a high one.
  const start = gpus.length && units < 2.5 ? left + (right - left) * 0.6 : left;
  const roof = low ? 0.5 : gpus.length && units > 2.5 ? 0.94 : units - 1;
  // Carriers do not get larger than they are, and not smaller where the shape has more places than there are bays.
  const [, , wide, tall] = bays.places[0];
  const [widest, tallest] = bays.upright ? [0.58, units > 2.5 ? 0.8 : 0.86] : [2.47, 0.46];
  const edge = Math.min(right, start + widest / wide);
  const end = start + (edge - start) * Math.max(...bays.places.map(([x]) => x + wide));
  return [start, ground, edge, Math.min(roof, ground + tallest / tall), end];
}

// How many disks the front of a server draws by itself: -1 when nobody knows, -2 when it is nothing but bays.
function drivesOf({ bays, disks }) {
  if (!bays?.places.length) return disks ?? -1;
  return bays.whole ? -2 : bays.places.length;
}

function paintBays(fields) {
  const { servers } = shown;
  const [places, looks] = [[], []];
  parts.owners = [];
  servers.forEach(({ units, off, cpu, gpus, bays }, index) => {
    const [left, ground, right, top] = fields[index];
    if (!right) return;
    const [across, up] = [UNIT, UNIT - 0.006 / units]; // as the front of the server is stretched
    const work = off ? -1 : Math.max(share(cpu), ...gpus, 0);
    bays.places.forEach(([x, y, wide, tall], bay) => {
      const look = BAY_LOOKS.indexOf(bays.states[bay]);
      places.push((left + x * (right - left)) * across - FACE / 2, (top - (y + tall) * (top - ground)) * up, wide * (right - left) * across, tall * (top - ground) * up);
      looks.push(look < 0 ? BAY_LOOKS.indexOf("unknown") : look, bay + index * 101, work);
      parts.owners.push(index);
    });
  });
  parts.disks.visible = parts.owners.length > 0;
  parts.bays.instanceCount = parts.owners.length;
  parts.bays.setAttribute("spot", instanced(parts.owners.flatMap((index) => [now[index].x, now[index].y, now[index].z]), 3));
  parts.bays.setAttribute("place", instanced(places, 4));
  parts.bays.setAttribute("look", instanced(looks, 3));
}

function paint(fresh) {
  const { servers, racks } = shown;
  // Three.js remembers how many copies the first drawing had. Without dispose() a new server would stay invisible.
  [parts.servers, parts.bays, parts.frames, parts.panels, parts.slots, parts.pads, parts.air.geometry].forEach((geometry) => geometry.dispose());
  const all = servers.map((server) => server.label).join("\n");
  if (all !== labelled) {
    labelled = all;
    parts.names.labels.value?.dispose();
    const { texture, cells } = paintNames(servers.map((server) => server.label));
    parts.names.labels.value = texture;
    parts.names.cells.value.copy(cells);
  }
  goal = servers.map(seatOf);
  const old = new Map(now.map((at) => [at.name, at]));
  const calm = motion.paused || pace.weak;
  now = servers.map((server, index) => {
    const at = fresh ? null : old.get(server.name);
    const [x, y, z] = goal[index];
    // New servers slide into the rack from the front.
    return at || { name: server.name, x, y, z: calm ? z : z + 1 + Math.min(index, 60) * 0.06 };
  });
  const set = (name, size, values) => parts.servers.setAttribute(name, instanced(values, size));
  set("spot", 3, now.flatMap(({ x, y, z }) => [x, y, z]));
  const fields = servers.map(fieldOf);
  set("info", 4, servers.flatMap((server, index) => [server.units, server.gpus.length, drivesOf(server), index]));
  set("field", 4, fields.flatMap(([left, ground, , top, end]) => [left, ground, end, top]));
  set("busy", 4, servers.flatMap((server, index) => [share(server.cpu), share(server.memory), share(server.heat), index]));
  set("tint", 3, servers.flatMap((server) => shade(server.color)));
  set("mark", 4, servers.flatMap((server) => [0, Number(server.off), Number(server.alarm), Number(shown.editing && server.pinned)]));
  ["gpuA", "gpuB", "gpuC", "gpuD"].forEach((name, four) => set(name, 4, servers.flatMap((server) => [0, 1, 2, 3].map((index) => server.gpus[four * 4 + index] ?? -1))));
  parts.servers.instanceCount = servers.length;
  paintBays(fields);

  const places = racks.map((rack) => spots.get(rack.id));
  const place = instanced(places.flatMap(({ x, z, tall }) => [x, z, tall]), 3);
  const tint = instanced(racks.flatMap((rack) => shade(rack.color)), 3);
  const state = instanced(racks.flatMap((rack) => [Math.max(share(rack.load), 0), share(rack.power), Number(shown.rack === rack.id)]), 3);
  [parts.frames, parts.panels, parts.slots, parts.pads].forEach((geometry) => {
    geometry.setAttribute("place", place);
    geometry.setAttribute("tint", tint);
    geometry.setAttribute("state", state);
    geometry.instanceCount = racks.length;
  });

  const each = Math.min(Math.floor(1600 / racks.length), 90);
  const count = each * racks.length;
  if (parts.seeds?.count !== count) parts.seeds = random(count, 4);
  const [airPlaces, airStates] = [new Float32Array(count * 3), new Float32Array(count * 2)];
  for (let index = 0; index < count; index += 1) {
    const owner = Math.floor(index / each);
    const { x, z, tall } = places[owner];
    airPlaces.set([x, z, tall], index * 3);
    airStates.set([Math.max(share(racks[owner].load), 0), Math.max(share(racks[owner].heat), 0)], index * 2);
  }
  space.paint(servers);
  parts.air.geometry = points({ seed: parts.seeds, place: new THREE.BufferAttribute(airPlaces, 3), state: new THREE.BufferAttribute(airStates, 2) }, count);
  light();
}

// Lights up the server under the pointer, the chosen one and the one in the hand.
function light() {
  const { mark } = parts.servers.attributes;
  if (!mark) return;
  shown.servers.forEach((server, index) => {
    const held = act?.kind === "move" && act.index === index;
    mark.setX(index, held ? 1.2 : server.name === shown.picked ? 1 : index === hover ? 0.4 : 0);
  });
  mark.needsUpdate = true;
}

// Moves the servers towards their place.
function slide(part) {
  let moved = false;
  now.forEach((at, index) => {
    const held = act?.kind === "move" && act.index === index;
    const [x, y, z] = held ? act.at : goal[index];
    if (at.x === x && at.y === y && at.z === z) return;
    const speed = held ? Math.min(part * 3, 1) : part;
    const left = Math.abs(x - at.x) + Math.abs(y - at.y) + Math.abs(z - at.z);
    if (left < 0.0008 || speed >= 1) Object.assign(at, { x, y, z });
    else {
      at.x += (x - at.x) * speed;
      at.y += (y - at.y) * speed;
      at.z += (z - at.z) * speed;
    }
    moved = true;
  });
  if (!moved) return;
  const { spot } = parts.servers.attributes;
  now.forEach((at, index) => spot.setXYZ(index, at.x, at.y, at.z));
  spot.needsUpdate = true;
  const bays = parts.bays.attributes.spot;
  parts.owners.forEach((index, bay) => bays.setXYZ(bay, now[index].x, now[index].y, now[index].z));
  bays.needsUpdate = true;
}

// --- camera ---------------------------------------------------------------------

// How far away the camera has to be to see a box of this size.
function farFor(wide, tall, deep, yaw, tilt) {
  const up = Math.tan((camera.fov * Math.PI) / 360);
  const [ahead, aside] = [Math.abs(Math.cos(yaw)), Math.abs(Math.sin(yaw))];
  const near = (wide * aside + deep * ahead) / 2;
  const flat = (wide * ahead + deep * aside) / 2 / (up * camera.aspect);
  const upright = (tall * Math.cos(tilt) + near * 2 * Math.sin(tilt)) / 2 / up / 0.86;
  return Math.max(flat, upright) * 1.06 + near;
}

function look(rack = null, turn = null) {
  focused = rack && spots.has(rack) ? rack : null;
  touched = !!focused;
  if (focused) {
    const spot = spots.get(focused);
    Object.assign(wish, { x: spot.x, y: (spot.tall + FOOT) / 2 + 0.06, z: spot.z - DEEP / 2, yaw: turn ?? 0.32, tilt: 0.12 });
    wish.far = farFor(1.1, spot.tall + 0.5, DEEP, wish.yaw, wish.tilt);
  } else {
    const rows = extent.deep / AISLE;
    Object.assign(wish, { x: extent.x, y: extent.tall / 2 + 0.04, z: extent.z, yaw: turn ?? (shown.editing ? 0.14 : 0.42), tilt: rows > 2 ? 0.62 : rows > 1 ? 0.42 : 0.17 });
    wish.far = farFor(extent.wide + 0.3, extent.tall + 0.45, extent.deep, wish.yaw, wish.tilt);
    whole = wish.far;
  }
  view.yaw -= Math.round((view.yaw - wish.yaw) / (Math.PI * 2)) * Math.PI * 2;
}

const sunk = (rack) => shared.rise.value[spots.get(rack)?.row] < 0.5;

function clearSight(part) {
  const row = focused ? spots.get(focused).row : -1;
  const front = Math.cos(view.yaw) > 0;
  shared.rise.value.forEach((value, index, rise) => {
    const hides = row >= 0 && (front ? index < row : index > row);
    rise[index] = Math.abs(value - Number(!hides)) < 0.002 ? Number(!hides) : value + (Number(!hides) - value) * part;
  });
}

function aim(part) {
  const before = view.far;
  Object.keys(view).forEach((key) => { view[key] += (wish[key] - view[key]) * part; });
  // From one end of space to the other the camera flies as fast near the racks as far away from them.
  if (part < 1) view.far = before * Math.exp(Math.min(Math.max(Math.log(wish.far / before) * part, -part * 0.75), part * 0.75));
  clearSight(part);
  const calm = motion.paused || touched || shown.editing || act;
  sway += ((calm ? 0 : Math.sin(clock * 0.16) * 0.1) - sway) * Math.min(part, 0.04);
  const { far } = view;
  const slope = Math.tan((camera.fov * Math.PI) / 360);
  const stage = space.stage(far, whole, slope);
  const { bent, star } = stage;
  // A planet turns by itself. On the way back to the racks the turn is undone.
  if (bent < 1) spin -= Math.round(spin / (Math.PI * 2)) * Math.PI * 2;
  else if (!act) spin += (clock - spun) * 0.07;
  spun = clock;
  const yaw = view.yaw + sway + spin * bent;
  const tilt = Math.min(view.tilt + bent * 0.22, 1.4);
  // The camera looks at the racks, then at the middle of the planet. The star stands above the middle of the picture.
  const middle = -space.radius * 0.94 - star * far * slope * 0.24;
  const [x, y, z] = [view.x + (extent.x - view.x) * bent, view.y + (middle - view.y) * bent * bent, view.z + (extent.z - view.z) * bent];
  shared.away.value = Math.max(far * 1.15, 5);
  camera.position.set(x + Math.sin(yaw) * Math.cos(tilt) * far, y + Math.sin(tilt) * far, z + Math.cos(yaw) * Math.cos(tilt) * far);
  if (!bent) camera.position.y = Math.max(camera.position.y, 0.08);
  camera.near = 0.05 + bent * far * 0.02;
  camera.far = 300 + bent * far * 3;
  camera.updateProjectionMatrix();
  camera.lookAt(x, y, z);
  camera.updateMatrixWorld();
  space.show(stage, camera);
  parts.mirrored.forEach((thing) => { thing.visible = bent < 0.25 && thing.geometry.instanceCount > 0; });
  glow.final.uniforms.split.value = 0.010 - 0.009 * bent;
  parts.sky.material.uniforms.yaw.value = yaw * 0.6;
}

const point = new THREE.Vector3();

// The names of the racks are buttons above them. The nearest names win where several would lie on top of each other.
function name() {
  const { clientWidth, clientHeight } = host;
  // All sizes are asked for before anything is written. In turns, the browser would work the page out again for every single rack.
  const sizes = new Map([...signs.children].map((sign) => [sign, [sign.offsetWidth / 2 + 3, sign.offsetHeight + 2]]));
  // On a planet the racks are too small for names.
  signs.style.opacity = Math.max(1 - space.bent * 2.5, 0).toFixed(2);
  signs.style.visibility = space.bent > 0.4 ? "hidden" : "";
  const taken = [];
  [...signs.children].filter((sign) => spots.has(sign.dataset.rack)).map((sign) => {
    const spot = spots.get(sign.dataset.rack);
    bend(point.set(spot.x, spot.tall + FOOT + 0.2, spot.z - 0.2), shared.globe.value);
    const away = sign.dataset.rack === shown.rack ? 0 : point.distanceTo(camera.position);
    point.project(camera);
    return { sign, away, seen: point.z < 1, x: ((point.x + 1) / 2) * clientWidth, y: Math.max(((1 - point.y) / 2) * clientHeight, 0) };
  }).sort((a, b) => a.away - b.away).forEach(({ sign, seen, x, y }) => {
    const [half, tall] = sizes.get(sign);
    // The name of a rack at the edge of the picture stays whole.
    const middle = Math.max(Math.min(x, clientWidth - half), half);
    const place = Math.max(y, roof + tall);
    const free = seen && space.bent < 0.4 && !sunk(sign.dataset.rack) && x > 0 && x < clientWidth && y < clientHeight && taken.every((other) => Math.abs(other.x - middle) > other.half + half || Math.abs(other.y - place) > tall);
    if (free) taken.push({ x: middle, y: place, half });
    sign.style.visibility = free ? "visible" : "hidden";
    if (free) sign.style.transform = `translate(-50%, -100%) translate(${middle.toFixed(1)}px, ${place.toFixed(1)}px)`;
  });
}

function render(part = 1) {
  shared.time.value = clock;
  aim(part);
  pace.draw(() => glow.render(scene, camera));
  name();
}

// The names of the racks stay below the title and the buttons, however many lines those take.
function clearHead() {
  roof = Math.max(...head.map((part) => part.offsetTop + part.offsetHeight)) + 4;
  redraw();
}

function resize() {
  if (!renderer || !host.clientWidth) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2) * pace.quality;
  renderer.setPixelRatio(ratio);
  renderer.setSize(host.clientWidth, host.clientHeight);
  const width = Math.round(host.clientWidth * ratio);
  const height = Math.round(host.clientHeight * ratio);
  glow.resize(width, height);
  const before = camera.aspect;
  camera.aspect = host.clientWidth / host.clientHeight;
  camera.updateProjectionMatrix();
  shared.screen.value.set(width, height);
  shared.pixels.value = height / Math.tan((camera.fov * Math.PI) / 360) / 2;
  shared.sharp.value = ratio;
  if (shown.racks.length && step !== stepFor(shown.racks)) {
    arrange(shown.racks);
    paint(true);
  }
  if (shown.racks.length && Math.abs(before - camera.aspect) > 0.02 && (!touched || focused)) {
    look(focused, wish.yaw);
    Object.assign(view, wish);
  }
  if (!running()) still();
}

const running = () => visible && !motion.paused && !pace.weak && !document.hidden && shown.racks.length > 0;

function tick(time) {
  frame = 0;
  if (!running()) return;
  frame = requestAnimationFrame(tick);
  const gap = time - last;
  if (gap < pace.gap) return;
  last = time;
  const seconds = Math.min(gap / 1000, 0.1);
  clock += seconds;
  slide(1 - Math.exp(-seconds * 7));
  render(1 - Math.exp(-seconds * (act ? 24 : 6)));
  if (!pace.slower(gap)) return;
  if (pace.weak) still();
  else resize();
}

// One picture without movement.
function still() {
  if (!renderer || !shown.racks.length || !host.clientWidth) return;
  slide(1);
  render(1);
}

function wake() {
  if (running() && !frame) {
    last = performance.now();
    pace.rest();
    frame = requestAnimationFrame(tick);
  } else if (!running() && visible) still();
}

const redraw = () => { if (!running()) still(); };

// --- pointer ----------------------------------------------------------------------

const ray = new THREE.Raycaster();
const body = new THREE.Box3();
const hit = new THREE.Vector3();
const wall = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);

function shoot(event) {
  const box = host.getBoundingClientRect();
  ray.setFromCamera(new THREE.Vector2(((event.clientX - box.left) / box.width) * 2 - 1, 1 - ((event.clientY - box.top) / box.height) * 2), camera);
}

function onWall(z) {
  wall.constant = -z;
  return ray.ray.intersectPlane(wall, hit);
}

function find(event) {
  if (space.bent > 0.02) return -1;
  shoot(event);
  let best = -1;
  let nearest = Infinity;
  now.forEach((at, index) => {
    if (sunk(shown.servers[index].rack)) return;
    body.min.set(at.x - FACE / 2, at.y, at.z - BODY);
    body.max.set(at.x + FACE / 2, at.y + shown.servers[index].units * UNIT, at.z);
    if (!ray.ray.intersectBox(body, hit)) return;
    const away = hit.distanceToSquared(ray.ray.origin);
    if (away < nearest) [best, nearest] = [index, away];
  });
  return best >= 0 && panelBefore(nearest) ? -1 : best;
}

// Whether a side panel hides what is this far away.
function panelBefore(reach) {
  const { origin, direction } = ray.ray;
  const sign = -Math.sign(direction.x);
  return sign !== 0 && shown.racks.some((rack) => {
    const { x, z, tall } = spots.get(rack.id);
    const far = (x + sign * SIDE - origin.x) / direction.x;
    if (far <= 0 || far * far >= reach || sunk(rack.id)) return false;
    ray.ray.at(far, hit);
    return hit.y > 0 && hit.y < tall + FOOT && hit.z < z && hit.z > z - DEEP;
  });
}

// The rack under the pointer. Of several rows the nearest one wins, and a near miss counts too.
function rackAt(event) {
  if (space.bent > 0.02) return null;
  shoot(event);
  let best = null;
  shown.racks.filter((rack) => !sunk(rack.id)).forEach((rack) => {
    const spot = spots.get(rack.id);
    const at = onWall(spot.z);
    if (!at) return;
    const miss = Math.max(Math.abs(at.x - spot.x) - 0.5, 0) + Math.max(at.y - spot.tall - FOOT - 0.3, -at.y - 0.3, 0);
    if (miss > 0.45) return;
    const score = (miss > 0.02 ? 1000 + miss * 100 : 0) + ray.ray.origin.distanceTo(at);
    if (!best || score < best.score) best = { rack, spot, y: at.y, score };
  });
  return best;
}

const OUT = 0.22; // how far a server comes out of the rack while it is moved

// "from" is where the server was grabbed, not where the pointer is by now.
function startMove(from, index) {
  const server = shown.servers[index];
  const { z } = spots.get(server.rack);
  shoot(from);
  const at = onWall(z);
  if (!at) return false;
  act = { kind: "move", index, server, gripX: at.x - goal[index][0], gripY: at.y - goal[index][1], at: [goal[index][0], goal[index][1], z + OUT], plan: null, z };
  light();
  return true;
}

function followMove(event) {
  const { server } = act;
  const over = rackAt(event);
  if (over) act.z = over.spot.z;
  const at = onWall(act.z + OUT);
  if (at) act.at = [at.x - act.gripX, Math.max(at.y - act.gripY, 0.02), act.z + OUT];
  const start = over ? Math.round((over.y - act.gripY - FOOT) / UNIT) + 1 : 0;
  const plan = over ? shown.plan(server.name, over.rack.id, start) : null;
  act.plan = plan;
  hideGhosts();
  if (plan) {
    showGhost(0, plan, server.units, !plan.ok ? "#f0504f" : plan.swaps.length ? "#3b93f7" : "#2fb95d");
    plan.swaps.forEach((other, index) => showGhost(index + 1, other, other.units, "#3b93f7"));
    Charts.showTip(event.clientX, event.clientY, server.label, plan.rows);
  } else Charts.hideTip();
  redraw();
}

function endMove(keep) {
  const { plan, server } = act;
  act = null;
  hideGhosts();
  Charts.hideTip();
  light();
  if (keep && plan) shown.move(server.name, plan);
  redraw();
}

// Beyond the racks there is space, and it takes longer steps. Servers can only be moved near the racks.
function zoom(part) {
  const slope = Math.tan((camera.fov * Math.PI) / 360);
  const { bent } = space.stage(wish.far, whole, slope);
  wish.far = Math.min(Math.max(wish.far * part ** (1 + bent), 0.9), shown.editing ? Math.max(whole * 1.8, 6) : space.end(slope));
  touched = true;
  // Far enough away the other rows come back.
  if (focused && wish.far > farFor(1.1, spots.get(focused).tall + 0.5, DEEP, wish.yaw, wish.tilt) * 1.7) focused = null;
}

function pan(x, y) {
  const size = (wish.far * Math.tan((camera.fov * Math.PI) / 360) * 2) / host.clientHeight;
  wish.x -= Math.cos(wish.yaw) * x * size;
  wish.z += Math.sin(wish.yaw) * x * size;
  wish.y = Math.min(Math.max(wish.y + y * size, 0.1), extent.tall + 1);
  touched = true;
}

function press(event) {
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (event.pointerType !== "touch" || shown.editing) event.target.setPointerCapture(event.pointerId);
  if (pointers.size > 1) {
    if (act?.kind === "move") endMove(false);
    act = { kind: "pinch", gap: 0 };
    return;
  }
  const index = find(event);
  const plain = event.button === 0 && !event.shiftKey;
  act = { kind: plain ? "turn" : "pan", index, moved: 0, grab: shown.editing && plain && index >= 0 && { clientX: event.clientX, clientY: event.clientY } };
}

function pinch(event, before) {
  const [a, b] = [...pointers.values()];
  const gap = Math.max(Math.hypot(a.x - b.x, a.y - b.y), 1);
  if (act.gap) {
    zoom(act.gap / gap);
    pan((event.clientX - before.x) / 2, (event.clientY - before.y) / 2);
  }
  act.gap = gap;
}

function drag(event) {
  const before = pointers.get(event.pointerId);
  if (before) pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (!before || !act) {
    if (event.pointerType !== "touch") hoverOver(event);
    return;
  }
  if (act.kind === "move") {
    followMove(event);
    return;
  }
  if (act.kind === "pinch") pinch(event, before);
  else {
    const [x, y] = [event.clientX - before.x, event.clientY - before.y];
    act.moved += Math.abs(x) + Math.abs(y);
    if (act.moved > 5) Charts.hideTip();
    if (act.grab) {
      if (act.moved > 5 && startMove(act.grab, act.index)) followMove(event);
      return;
    }
    if (act.kind === "pan") pan(x, y);
    else {
      wish.yaw -= x * 0.006;
      wish.tilt = Math.min(Math.max(wish.tilt + y * 0.004, -0.05), 1.25);
      touched ||= act.moved > 5;
    }
  }
  redraw();
}

function hoverOver(event) {
  const index = find(event);
  event.target.style.cursor = index < 0 ? "grab" : shown.editing ? "move" : "pointer";
  if (index !== hover) {
    hover = index;
    light();
    redraw();
  }
  if (index >= 0) Charts.showTip(event.clientX, event.clientY, shown.servers[index].label, shown.servers[index].rows);
  else Charts.hideTip();
}

// The middle of the front of a server on the screen, in pixels of the stage.
function middleOf(index) {
  const at = now[index];
  point.set(at.x, at.y + shown.servers[index].units * UNIT, at.z).project(camera);
  return { x: ((point.x + 1) / 2) * host.clientWidth, y: ((1 - point.y) / 2) * host.clientHeight };
}

let tap = { time: 0, index: -1, x: 0, y: 0 };

// Browsers do not report a double tap of a finger everywhere, so both kinds are counted here.
function clicked(event, index) {
  const [time, name] = [performance.now(), shown.servers[index]?.name ?? null];
  const twice = time - tap.time < 420 && tap.index === index && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) < 24;
  tap = { time: twice ? 0 : time, index, x: event.clientX, y: event.clientY };
  if (!twice) {
    shown.pick(name);
    return;
  }
  Charts.hideTip();
  if (name !== null && shown.twice(name, middleOf(index))) return;
  const at = rackAt(event);
  look(at && focused !== at.rack.id ? at.rack.id : null);
  redraw();
}

function release(event, keep) {
  pointers.delete(event.pointerId);
  const done = act;
  if (done?.kind === "move") {
    if (keep) followMove(event);
    endMove(keep);
  } else {
    act = null;
    if (done?.moved <= 5 && keep && event.button === 0) clicked(event, done.index);
  }
}

function bindPointer() {
  const canvas = renderer.domElement;
  canvas.addEventListener("pointerdown", press);
  canvas.addEventListener("pointermove", drag);
  canvas.addEventListener("pointerup", (event) => release(event, true));
  canvas.addEventListener("pointercancel", (event) => release(event, false));
  canvas.addEventListener("pointerleave", () => {
    Charts.hideTip();
    if (act || hover < 0) return;
    hover = -1;
    light();
    redraw();
  });
  canvas.addEventListener("contextmenu", (event) => event.preventDefault());
  canvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    zoom(Math.exp(Math.min(Math.max(event.deltaY, -120), 120) * 0.0014));
    redraw();
  }, { passive: false });
  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && act?.kind === "move") endMove(false);
  });
}

// --- start ----------------------------------------------------------------------------

function start() {
  try {
    renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false, powerPreference: "high-performance" });
  } catch {
    return false;
  }
  pace = new Pace(renderer, "racks");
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
  const measure = new ResizeObserver(clearHead);
  head.forEach((part) => measure.observe(part));
  new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    wake();
  }).observe(host);
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("motion-change", wake);
  bindPointer();
  return true;
}

// next: { servers: [{ name, label, rack, start_u, units, color, off, alarm, cpu, memory, heat, gpus: [0..1 | -1 | -2], disks, pinned, rows,
//                     bays: { places: [[left, top, width, height] in shares of the field], states: [one of BAY_LOOKS], upright, whole } }],
//         racks: [{ id, units, color, load, power, heat }], editing, picked, rack,
//         plan(name, rack, start), move(name, plan), pick(name), twice(name, spot on the stage) }
function update(next) {
  const shape = (racks) => racks.map((rack) => `${rack.id} ${rack.units}`).join("\n");
  const [before, first, edited] = [shape(shown.racks), !shown.racks.length, shown.editing !== next.editing];
  // A server that is being dragged stays in the hand while new values arrive.
  const held = act?.kind === "move" ? act.server.name : null;
  if (held) {
    const index = next.servers.findIndex((server) => server.name === held);
    if (index < 0 || !next.editing) endMove(false);
    else Object.assign(act, { index, server: next.servers[index] });
  }
  shown = next;
  hover = -1;
  shared.editing.value = Number(next.editing);
  renderer.domElement.style.touchAction = next.editing ? "none" : "pan-y";
  if (!next.racks.length) return;
  if (before !== shape(next.racks)) {
    arrange(next.racks);
    if (first || !touched || (focused && !spots.has(focused))) look();
    if (first) Object.assign(view, wish, motion.paused ? {} : { yaw: wish.yaw + 0.5, far: wish.far * 1.35 });
  } else if (edited && !focused) look();
  paint(first);
  wake();
}

if (host && start()) {
  window.RackScene = {
    update,
    look(rack) { look(rack); redraw(); },
    flip() { look(focused, Math.cos(wish.yaw) > 0 ? Math.PI - 0.38 : null); redraw(); }
  };
  window.dispatchEvent(new CustomEvent("rack-scene-ready"));
}
