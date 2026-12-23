// What the 3D pictures share: the sky, points of light, the haze around bright things and small helpers.
// Used by cluster3d.js (overview) and hardware3d.js (racks).
import * as THREE from "./vendor/three/three.module.min.js";

// pow of a number below zero has no result in a shader, so everything is kept at zero or more.
export const HEAD = `
  uniform float time;
  uniform float load;
`;

export const POINT_FRAGMENT = `
  varying vec3 vTint;
  varying float vLight;
  void main() {
    float d = length(gl_PointCoord - 0.5) * 2.0;
    if (d > 1.0) discard;
    float light = exp(-d * d * 5.0) + 0.9 * smoothstep(0.34, 0.12, d);
    gl_FragColor = vec4((vTint + vec3(0.5) * smoothstep(0.3, 0.0, d)) * light * vLight, 1.0);
  }
`;

export const FULL_VERTEX = `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.99999, 1.0);
  }
`;

export const SKY_FRAGMENT = `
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

export const LIGHT = { transparent: true, blending: THREE.AdditiveBlending, depthWrite: false };

export function random(count, size) {
  return new THREE.BufferAttribute(Float32Array.from({ length: count * size }, Math.random), size);
}

export function points(attributes, count) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(count * 3), 3));
  Object.entries(attributes).forEach(([name, values]) => geometry.setAttribute(name, values));
  return geometry;
}

export const shade = (color) => new THREE.Color(color).toArray();

export function instanced(values, size) {
  return new THREE.InstancedBufferAttribute(Float32Array.from(values), size);
}

// Watches how long one picture takes. A slow computer gets a coarser picture, and at last one that stands still.
export class Pace {
  constructor(renderer) {
    const gl = renderer.getContext();
    const about = gl.getExtension("WEBGL_debug_renderer_info");
    // Drawn by the processor, as on many remote desktops: one picture for every new state is enough.
    this.weak = /swiftshader|llvmpipe|software|basic render/i.test(about ? gl.getParameter(about.UNMASKED_RENDERER_WEBGL) : "");
    this.quality = this.weak ? 0.6 : 1;
    this.tries = 2;
    this.rest();
  }

  // The first pictures after a pause are slow on every computer and say nothing.
  rest() {
    [this.skip, this.mean, this.smooth] = [30, 16, 0];
  }

  // Takes the milliseconds since the last picture. True when the quality changed or the movement has to stop.
  slower(gap) {
    if (this.skip > 0 || gap > 250) {
      this.skip = Math.max(this.skip - 1, 0);
      return false;
    }
    this.mean += (Math.min(gap, 120) - this.mean) * 0.025;
    this.smooth = this.mean < 19 ? this.smooth + 1 : 0;
    if (this.mean > (this.quality > 0.8 ? 25 : 40)) {
      if (this.quality > 0.55) this.quality -= 0.22;
      else this.weak = true;
    } else if (this.quality < 1 && this.tries && this.smooth > 900) {
      // Smooth for a quarter of a minute: something else may have kept the computer busy before.
      this.tries -= 1;
      this.quality = Math.min(this.quality + 0.22, 1);
    } else return false;
    this.rest();
    return true;
  }
}

// Light spreads around bright things: the picture is made smaller step by step and added up again.
export class Glow {
  constructor(renderer, time) {
    this.renderer = renderer;
    this.scene = new THREE.Scene();
    this.camera = new THREE.Camera();
    this.quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
    this.quad.frustumCulled = false;
    this.scene.add(this.quad);
    const flat = { depthTest: false, depthWrite: false };
    const make = (fragmentShader, uniforms, options = {}) => new THREE.ShaderMaterial({ vertexShader: FULL_VERTEX, fragmentShader, uniforms, ...flat, ...options });
    this.shrink = make(SHRINK_FRAGMENT, { picture: { value: null }, texel: { value: new THREE.Vector2() }, floorLight: { value: 0 } });
    this.grow = make(GROW_FRAGMENT, { picture: { value: null }, texel: { value: new THREE.Vector2() }, strength: { value: 1 } }, { transparent: true, blending: THREE.AdditiveBlending });
    this.final = make(FINAL_FRAGMENT, { picture: { value: null }, halo: { value: null }, time });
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
    const { renderer } = this;
    look.uniforms.picture.value = source.texture;
    look.uniforms.texel?.value.set(1 / source.width, 1 / source.height);
    this.quad.material = look;
    renderer.setRenderTarget(target);
    renderer.render(this.scene, this.camera);
  }

  render(scene, camera) {
    const { renderer } = this;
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
