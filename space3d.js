// The way out from the racks: the floor bends to a planet with the racks on its top, the planet shrinks to a star with
// the servers around it, and that star is the brightest one of Aquila, the constellation this program is named after.
// Used by hardware3d.js.
import * as THREE from "./vendor/three/three.module.min.js";
import { HEAD, LIGHT, POINT_FRAGMENT, points, shade } from "./scene-kit.js";

export const TILE = 0.5; // the tiles of the floor

const [BENDS, ROUND] = [1.9, 7]; // the floor bends between these distances, in times of the view of all racks
const [LAST, SMALL, POINT] = [0.011, 0.02, 0.085]; // size of the planet on the screen, in halves of the height: at the end, as a star, before that
const RING = [1.42, 2.2];

// The constellation: where its stars are and how bright each of them is, and the lines between them. The first is Altair.
const AQUILA = {
  stars: [[0.5, 0.36, 3.4], [0.44, 0.27, 2.2], [0.55, 0.45, 1.9], [0.66, 0.3, 1.8], [0.71, 0.26, 1.6], [0.5, 0.56, 2], [0.38, 0.72, 1.9], [0.64, 0.79, 1.9], [0.3, 0.52, 1.7]],
  lines: [[1, 0], [0, 2], [1, 4], [4, 3], [0, 5], [2, 5], [5, 7], [5, 8], [8, 6]]
};

const ease = (low, high, value) => {
  const part = Math.min(Math.max((value - low) / (high - low), 0), 1);
  return part * part * (3 - 2 * part);
};

// Every place of the scene goes through this. "globe" is the middle of the racks, how much the floor is bent (1 / radius)
// and how far it has come on the way to a planet (0 to 1).
export const BEND = `
  uniform vec4 globe;
  vec3 bend(vec3 p) {
    vec2 way = p.xz - globe.xy;
    float r = length(way);
    float a = r * globe.z;
    if (a < 1e-6) return p;
    float s = sin(a * 0.5);
    way *= sin(a) * (1.0 / globe.z + p.y) / r;
    return vec3(globe.x + way.x, p.y * cos(a) - 2.0 * s * s / globe.z, globe.y + way.y);
  }
`;

// The same for one place outside of the shaders.
export function bend(point, globe) {
  const [x, z] = [point.x - globe.x, point.z - globe.y];
  const r = Math.hypot(x, z);
  const a = r * globe.z;
  if (a < 1e-6) return point;
  const out = (Math.sin(a) * (1 / globe.z + point.y)) / r;
  return point.set(globe.x + x * out, point.y * Math.cos(a) - (2 * Math.sin(a / 2) ** 2) / globe.z, globe.y + z * out);
}

const NOISE = `
  float grain(vec3 p) {
    p = fract(p * vec3(0.1031, 0.1030, 0.0973));
    p += dot(p, p.yzx + 33.33);
    return fract((p.x + p.y) * p.z);
  }
  float noise(vec3 p) {
    vec3 i = floor(p);
    vec3 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    vec4 low = vec4(grain(i), grain(i + vec3(1, 0, 0)), grain(i + vec3(0, 1, 0)), grain(i + vec3(1, 1, 0)));
    vec4 high = vec4(grain(i + vec3(0, 0, 1)), grain(i + vec3(1, 0, 1)), grain(i + vec3(0, 1, 1)), grain(i + vec3(1, 1, 1)));
    vec4 deep = mix(low, high, f.z);
    vec2 flat_ = mix(deep.xy, deep.zw, f.y);
    return mix(flat_.x, flat_.y, f.x);
  }
`;

const GROUND_VERTEX = `
  ${BEND}
  uniform float reach;  // from the middle to the edge of the floor
  uniform float lift;
  varying vec2 vSpot;
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vDown;
  void main() {
    vSpot = position.xz * reach + globe.xy;
    vDown = length(position.xz) * reach * globe.z;
    vec2 way = normalize(position.xz + vec2(1e-6, 0.0));
    vNormal = vec3(way.x * sin(vDown), cos(vDown), way.y * sin(vDown));
    vec3 at = bend(vec3(vSpot.x, lift, vSpot.y));
    vView = cameraPosition - at;
    gl_Position = projectionMatrix * viewMatrix * vec4(at, 1.0);
  }
`;

// The body of the planet: sea and land, lit from one side, with a thin air around it. It is not there while the floor is flat.
const BODY_FRAGMENT = `
  ${HEAD}
  ${NOISE}
  uniform vec4 globe;
  uniform vec3 sun;
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vDown;
  void main() {
    vec3 n = normalize(vNormal);
    float facing = max(dot(n, normalize(vView)), 0.0);
    float height = noise(n * 2.3 + 4.0) * 0.56 + noise(n * 5.6 + 9.0) * 0.30 + noise(n * 14.0) * 0.14;
    float land = smoothstep(0.50, 0.545, height);
    float shore = 1.0 - smoothstep(0.0, 0.035, abs(height - 0.52));
    float cloud = smoothstep(0.52, 0.80, noise(n * vec3(3.0, 6.0, 3.0) + vec3(time * 0.03, 0.0, time * 0.02)));
    // The sun rises when the floor has become a planet. Near the racks it stays as dark as it was.
    float grown = smoothstep(0.40, 1.0, globe.w);
    float day = smoothstep(-0.30, 0.95, dot(n, sun)) * grown;
    vec3 color = mix(vec3(0.0014, 0.0060, 0.0180), vec3(0.0040, 0.0125, 0.0230), land);
    color += mix(vec3(0.003, 0.040, 0.140), mix(vec3(0.006, 0.075, 0.130), vec3(0.030, 0.120, 0.170), smoothstep(0.52, 0.72, height)), land) * day * 1.5;
    color += vec3(0.02, 0.28, 0.56) * shore * (0.02 + 0.10 * grown + 0.22 * day);
    color += vec3(0.10, 0.15, 0.20) * cloud * day * day;
    // Towns that light up at night, and more of them the more there is to do.
    vec3 cell = n * 30.0;
    float town = step(0.80 - 0.12 * load, grain(floor(cell))) * land;
    float lamp = smoothstep(0.42, 0.05, length(fract(cell) - 0.5));
    color += vec3(1.0, 0.48, 0.14) * town * lamp * (1.0 - day * 0.8) * 0.55 * grown * clamp(1.4 - fwidth(cell.x + cell.z) * 1.1, 0.0, 1.0);
    float air = pow(1.0 - facing, 3.2);
    color += mix(vec3(0.010, 0.10, 0.42), vec3(0.05, 0.48, 0.88), day) * air * (0.12 + 0.23 * grown + 1.1 * day);
    float edge = mix(smoothstep(2.9, 1.2, vDown / max(globe.w, 0.05)), 1.0, globe.w);
    gl_FragColor = vec4(color, smoothstep(0.0, 0.22, globe.w) * edge);
  }
`;

// The net on the floor. From far away wider nets take over, because the narrow one would only flicker.
const NET_FRAGMENT = `
  ${HEAD}
  uniform vec4 room;   // middle and half size of the racks
  uniform vec4 globe;
  varying vec2 vSpot;
  varying float vDown;
  vec2 net(vec2 p) {
    vec2 wide = fwidth(p) * 1.2 + 0.012;
    vec2 near = 0.5 - abs(fract(p) - 0.5);
    vec2 lines = (1.0 - smoothstep(vec2(0.0), wide, near)) * clamp(1.4 - wide * 2.2, 0.0, 1.0);
    vec2 dots = 1.0 - smoothstep(vec2(0.0), wide * 3.0, near);
    return vec2(max(lines.x, lines.y), dots.x * dots.y);
  }
  void main() {
    vec2 fine = net(vSpot / ${TILE.toFixed(1)});
    float far = length(max(abs(vSpot - room.xy) - room.zw, 0.0));
    float wave = fract(time * 0.10) * 9.0;
    float later = fract(time * 0.10 + 0.5) * 9.0;
    float pulse = exp(-abs(far - wave) * 2.4) * exp(-wave * 0.22) + exp(-abs(far - later) * 2.4) * exp(-later * 0.22);
    pulse *= smoothstep(0.0, 0.4, far);
    float fall = exp(-far * far * 0.035);
    vec3 color = mix(vec3(0.03, 0.42, 0.90), vec3(0.02, 0.18, 0.70), smoothstep(0.0, 6.0, far));
    float light = fine.x * (0.13 + 1.2 * pulse) * fall + fine.y * 0.55 * fall + pulse * 0.05 * fall;
    if (globe.w > 0.0) {
      // Rings of light run from the racks down to the other end of the planet.
      float ring = exp(-abs(vDown - fract(time * 0.055) * 3.5) * 16.0) + exp(-abs(vDown - fract(time * 0.055 + 0.5) * 3.5) * 16.0);
      vec2 middle = net(vSpot / ${(TILE * 4).toFixed(1)});
      vec2 broad = net(vSpot / ${(TILE * 16).toFixed(1)});
      light += globe.w * (middle.x * (0.05 + 0.50 * ring) + broad.x * (0.16 + 0.9 * ring) + broad.y * 0.7 + ring * 0.07);
      color = mix(color, vec3(0.05, 0.46, 0.88), globe.w * 0.7);
    }
    gl_FragColor = vec4(color * light, 1.0);
  }
`;

// Places around the planet, in times of its radius as it is seen from the camera.
const AROUND_VERTEX = `
  uniform vec4 globe;
  uniform float reach;
  varying vec2 vAt;
  void main() {
    float round_ = 1.0 / globe.z;
    vec3 middle = (viewMatrix * vec4(globe.x, -round_, globe.y, 1.0)).xyz;
    float away = length(middle);
    vec3 ahead = middle / away;
    vec3 aside = normalize(cross(ahead, vec3(0.0, 1.0, 0.0)));
    vAt = position.xy * reach;
    float size = round_ / sqrt(max(1.0 - round_ * round_ / (away * away), 0.02));
    gl_Position = projectionMatrix * vec4(middle + (aside * vAt.x + cross(aside, ahead) * vAt.y) * size, 1.0);
  }
`;

const HALO_FRAGMENT = `
  uniform vec4 globe;
  uniform vec2 shine;  // where the sun is, on the screen
  varying vec2 vAt;
  void main() {
    float d = length(vAt);
    float out_ = max(d - 1.0, 0.0);
    float side = 0.5 + 0.5 * dot(vAt / max(d, 0.001), shine);
    float light = (exp(-out_ * 26.0) * 0.55 + exp(-out_ * 6.0) * 0.16) * smoothstep(1.8, 1.2, d);
    vec3 color = mix(vec3(0.02, 0.16, 0.70), vec3(0.10, 0.65, 1.0), side);
    gl_FragColor = vec4(color * light * (0.25 + 1.35 * side * side) * smoothstep(0.35, 1.0, globe.w), 1.0);
  }
`;

// The ring: data on its way around the planet.
const RING_VERTEX = `
  uniform vec4 globe;
  varying vec2 vAt;
  void main() {
    vAt = position.xy;
    float round_ = 1.0 / globe.z;
    vec3 at = vec3(position.x, position.y * 0.30 - position.x * 0.12, position.y * 0.95) * round_ * mix(0.75, 1.0, smoothstep(0.5, 1.0, globe.w));
    gl_Position = projectionMatrix * viewMatrix * vec4(at + vec3(globe.x, -round_, globe.y), 1.0);
  }
`;

const RING_FRAGMENT = `
  ${HEAD}
  uniform vec4 globe;
  varying vec2 vAt;
  float hash(float n) { return fract(sin(n * 91.3458) * 47453.5453); }
  void main() {
    float part = (length(vAt) - ${RING[0].toFixed(2)}) / ${(RING[1] - RING[0]).toFixed(2)};
    float lanes = part * 26.0;
    float lane = floor(lanes);
    float soft = clamp(fwidth(lanes), 0.02, 1.0);
    float body = mix(smoothstep(0.0, 0.2 + soft, fract(lanes)) * smoothstep(1.0, 0.8 - soft, fract(lanes)), 0.6, smoothstep(0.4, 1.0, soft));
    float dense = mix(0.10 + 0.90 * hash(lane * 1.7 + 0.3), 0.5, smoothstep(0.4, 1.0, soft)) * (1.0 - 0.85 * smoothstep(0.03, 0.0, abs(part - 0.62)));
    float way = atan(vAt.y, vAt.x) / 6.28318;
    float dash = fract(way * floor(2.0 + hash(lane + 5.0) * 5.0) - time * (0.05 + 0.05 * hash(lane + 9.0)) + hash(lane));
    float spark = smoothstep(0.72, 1.0, dash) * step(0.35, hash(lane + 2.0));
    vec3 color = mix(vec3(0.05, 0.52, 0.92), vec3(0.10, 0.26, 0.95), smoothstep(0.1, 0.9, part));
    float light = body * dense * (0.13 + 1.1 * spark) * smoothstep(0.0, 0.06, part) * smoothstep(1.0, 0.80, part);
    gl_FragColor = vec4(color * light * smoothstep(0.5, 1.0, globe.w), 1.0);
  }
`;

// What belongs to the star is placed on the screen: "position" is measured from it, in halves of the height.
const ON_SCREEN = `
  uniform vec4 globe;
  uniform vec2 screen;
  uniform float star;
  vec4 beside(vec2 at) {
    vec4 middle = projectionMatrix * viewMatrix * vec4(globe.x, -1.0 / globe.z, globe.y, 1.0);
    return vec4(middle.xy / middle.w + at * vec2(screen.y / screen.x, 1.0), 0.0, 1.0);
  }
`;

const STAR_VERTEX = `
  ${ON_SCREEN}
  varying vec2 vAt;
  void main() {
    vAt = position.xy;
    gl_Position = beside(position.xy);
  }
`;

const STAR_FRAGMENT = `
  ${HEAD}
  uniform float star;
  uniform vec3 tint;
  varying vec2 vAt;
  void main() {
    float d = length(vAt);
    vec2 a = abs(vAt);
    vec2 b = abs(vec2(vAt.x + vAt.y, vAt.x - vAt.y)) * 0.7071;
    float beat = 1.0 + 0.10 * sin(time * 1.7) + 0.05 * sin(time * 4.3 + 1.0);
    float rays = exp(-a.x * 130.0 - a.y * 5.2) + exp(-a.y * 130.0 - a.x * 3.6) + 0.30 * (exp(-b.x * 210.0 - b.y * 13.0) + exp(-b.y * 210.0 - b.x * 13.0));
    float fade = max(1.0 - d, 0.0);
    vec3 color = vec3(9.0) * exp(-d * d * 3200.0);
    color += mix(tint, vec3(1.0), 0.5) * rays * 1.7 * beat * fade;
    color += tint * 0.0045 / (d * d + 0.0045) * fade * fade * 0.8;
    gl_FragColor = vec4(color * star * star, 1.0);
  }
`;

// Every server is a small star of this cluster of stars: its color says how it is, its light how much it has to do.
const SERVERS_VERTEX = `
  ${HEAD}
  ${ON_SCREEN}
  uniform float big;  // the fewer they are, the bigger
  attribute vec4 seed;
  attribute vec3 tint;
  attribute vec2 state;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float far = 0.075 + 0.27 * pow(seed.y, 0.8);
    float turn = seed.x * 6.28318 + time * 0.012 / (0.12 + far) + far * 5.0;
    vec2 at = vec2(cos(turn), sin(turn) * 0.52 + (seed.z - 0.5) * 0.22) * far * smoothstep(0.25, 1.0, star);
    gl_Position = beside(vec2(at.x * 0.94 - at.y * 0.34, at.x * 0.34 + at.y * 0.94));
    gl_PointSize = max(screen.y * (0.010 + 0.012 * state.x + 0.006 * state.y) * big, 3.0);
    vTint = tint;
    vLight = smoothstep(0.35, 1.0, star) * (0.55 + 0.9 * state.x + 0.6 * state.y) * (0.75 + 0.25 * sin(time * (1.0 + seed.w * 2.0) + seed.x * 40.0));
  }
`;

const EAGLE_VERTEX = `
  ${HEAD}
  ${ON_SCREEN}
  attribute float size;
  varying vec3 vTint;
  varying float vLight;
  void main() {
    gl_Position = beside(position.xy);
    gl_PointSize = size * screen.y * 0.0075;
    vTint = vec3(0.45, 0.75, 1.0);
    vLight = smoothstep(0.55, 1.0, star) * (0.85 + 0.25 * sin(time * 1.4 + position.x * 30.0));
  }
`;

const EAGLE_FRAGMENT = `
  varying float vLight;
  void main() { gl_FragColor = vec4(vec3(0.05, 0.16, 0.30) * vLight, 1.0); }
`;

// A disc of rings around the racks that can close to a ball.
function disc(rings, parts) {
  const [corners, index] = [[0, 0, 0], []];
  for (let ring = 1; ring <= rings; ring += 1) {
    for (let part = 0; part < parts; part += 1) {
      const turn = (part / parts) * Math.PI * 2;
      corners.push((Math.cos(turn) * ring) / rings, 0, (Math.sin(turn) * ring) / rings);
      const [here, next] = [1 + (ring - 1) * parts + part, 1 + (ring - 1) * parts + ((part + 1) % parts)];
      if (ring === 1) index.push(0, next, here);
      else index.push(here - parts, next - parts, next, here - parts, next, here);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(corners, 3));
  geometry.setIndex(index);
  return geometry;
}

export class Space {
  // add() and material() put a thing into the scene, shared are the values that all shaders know.
  constructor(add, material, shared) {
    this.shared = shared;
    this.bent = 0;
    this.star = 0;
    this.radius = 11;
    this.own = { reach: { value: 30 }, room: { value: new THREE.Vector4(0, 0, 1, 1) }, sun: { value: new THREE.Vector3(0, 1, 0) }, shine: { value: new THREE.Vector2(-0.7, 0.7) }, star: { value: 0 }, big: { value: 1 }, tint: { value: new THREE.Color(0.2, 0.6, 1) } };
    const { own } = this;
    const flat = { depthTest: false };
    const ground = disc(56, 96);
    this.body = add(ground, material(GROUND_VERTEX, BODY_FRAGMENT, { ...own, lift: { value: 0 } }, { transparent: true }), 1);
    this.net = add(ground, material(GROUND_VERTEX, NET_FRAGMENT, { ...own, lift: { value: 0.006 } }, LIGHT), 2);
    this.halo = add(new THREE.PlaneGeometry(2, 2), material(AROUND_VERTEX, HALO_FRAGMENT, { ...own, reach: { value: 1.8 } }, { ...LIGHT, side: THREE.DoubleSide }), 4);
    this.ring = add(new THREE.RingGeometry(...RING, 160, 1), material(RING_VERTEX, RING_FRAGMENT, own, { ...LIGHT, side: THREE.DoubleSide }), 5);
    this.sun = add(new THREE.PlaneGeometry(2, 2), material(STAR_VERTEX, STAR_FRAGMENT, own, { ...LIGHT, ...flat }), 8);
    this.servers = add(points({}, 1), material(SERVERS_VERTEX, POINT_FRAGMENT, own, { ...LIGHT, ...flat }), 8, THREE.Points);
    // The cluster is Altair. The others are placed around it.
    const { stars, lines } = AQUILA;
    const place = ([x, y]) => [(x - stars[0][0]) * 1.75, (stars[0][1] - y) * 1.75, 0];
    const eagle = new THREE.BufferGeometry();
    eagle.setAttribute("position", new THREE.Float32BufferAttribute(stars.slice(1).flatMap(place), 3));
    eagle.setAttribute("size", new THREE.Float32BufferAttribute(stars.slice(1).map((star) => star[2]), 1));
    const wings = new THREE.BufferGeometry();
    wings.setAttribute("position", new THREE.Float32BufferAttribute(lines.flatMap((line) => line.flatMap((star) => place(stars[star]))), 3));
    wings.setAttribute("size", new THREE.Float32BufferAttribute(lines.flatMap(() => [1, 1]), 1));
    this.eagle = [
      add(eagle, material(EAGLE_VERTEX, POINT_FRAGMENT, own, { ...LIGHT, ...flat }), 8, THREE.Points),
      add(wings, material(EAGLE_VERTEX, EAGLE_FRAGMENT, own, { ...LIGHT, ...flat }), 7, THREE.LineSegments)
    ];
  }

  // The planet is as big as the racks need it. They stand on its top and cover a small part of it.
  fit({ x, z, wide, deep }) {
    this.radius = Math.max((Math.hypot(wide, deep) / 2 + 1) * 1.9, 11);
    this.own.room.value.set(x, z, wide / 2, deep / 2);
    this.own.reach.value = this.radius * Math.PI;
    this.shared.globe.value.set(x, z, 0, 0);
  }

  // servers: [{ color, cpu, alarm }]
  paint(servers) {
    if (this.seeds?.count !== servers.length) this.seeds = new THREE.BufferAttribute(Float32Array.from({ length: servers.length * 4 }, (_, index) => ((index + 1) * [0.618, 0.755, 0.57, 0.819][index % 4]) % 1), 4);
    const values = (list, size) => new THREE.BufferAttribute(Float32Array.from(list), size);
    this.servers.geometry.dispose();
    this.servers.geometry = points({ seed: this.seeds, tint: values(servers.flatMap(({ color }) => shade(color)), 3), state: values(servers.flatMap(({ cpu, alarm }) => [Math.min(Math.max(cpu || 0, 0), 1), Number(!!alarm)]), 2) }, servers.length);
    const all = servers.map(({ color }) => new THREE.Color(color)).reduce((sum, color) => sum.add(color), new THREE.Color(0, 0, 0)).multiplyScalar(1 / Math.max(servers.length, 1));
    this.own.big.value = 1 + 1.4 * Math.exp((1 - servers.length) / 8);
    this.own.tint.value.copy(all).lerp(new THREE.Color(0.10, 0.45, 1), 0.4);
  }

  // The farthest place the camera can go to. "slope" is half the height of the picture at a distance of one.
  end(slope) {
    return this.radius / (LAST * slope);
  }

  // How far the way out has come when the camera is this far away. "whole" is where all racks fill the picture.
  stage(far, whole, slope) {
    return { bent: ease(Math.log(BENDS), Math.log(ROUND), Math.log(far / whole)), star: 1 - ease(SMALL, POINT, this.radius / (far * slope)) };
  }

  show({ bent, star }, camera) {
    Object.assign(this, { bent, star });
    const { globe, deep } = this.shared;
    globe.value.z = bent / this.radius;
    globe.value.w = bent;
    deep.value = bent;
    this.own.star.value = star;
    this.body.visible = bent > 0;
    this.halo.visible = bent > 0.35 && star < 1;
    this.ring.visible = bent > 0.5 && star < 1;
    [this.sun, this.servers, ...this.eagle].forEach((part) => { part.visible = star > 0; });
    if (!bent) return;
    // The light comes from the upper left, wherever the camera stands.
    const { elements } = camera.matrixWorld;
    this.own.sun.value.set(...[0, 1, 2].map((axis) => elements[axis] * -0.66 + elements[4 + axis] * 0.50 + elements[8 + axis] * 0.42)).normalize();
  }
}
