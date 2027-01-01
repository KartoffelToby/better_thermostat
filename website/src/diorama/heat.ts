import { DoubleSide, FramebufferTexture, LinearFilter, Mesh, PlaneGeometry, Scene, ShaderMaterial, Vector2, type Camera, type IUniform, type WebGLRenderer } from "three";
import scene from "./model/scene.json";

const { radiator } = scene;
const number = (value: number): string => value.toFixed(3);

/** The height at which the hot air has cooled down, and how far it stands in front of the radiator. `scene/heat.py` has the same. */
const ceases = 2.3;
const away = 0.022;

/** How strongly the radiator glows during a boost. */
export const brightestGlow = 0.75;

/** GLSL for a surface: colours the radiator and lets it glow. It is hottest at the top, on the side where the water comes in. The glow outshines the lamps, or their light would bleach it. */
export const heating = /* glsl */ `
  uniform float heat;
  const vec3 radiatorLow = vec3(${number(radiator.left - 0.004)}, ${number(radiator.low - 0.004)}, ${number(-radiator.front - 0.12)});
  const vec3 radiatorHigh = vec3(${number(radiator.right + 0.004)}, ${number(radiator.top + 0.004)}, ${number(-radiator.front + 0.004)});
  float heatAt(vec3 place) {
    vec3 inside = step(radiatorLow, place) * step(place, radiatorHigh);
    float high = smoothstep(${number(radiator.low)}, ${number(radiator.top)}, place.y);
    float far = smoothstep(${number(radiator.right + 0.6)}, ${number(radiator.left)}, place.x);
    return inside.x * inside.y * inside.z * heat * (0.5 + 0.7 * high) * far;
  }
  vec3 heated(vec3 colour, float hot) {
    return mix(colour, vec3(0.716, 0.069, 0.002), min(0.9, 1.9 * hot));
  }
  float leftOfTheLamps(float hot) {
    return 1.0 - 0.5 * min(1.0, 2.2 * hot);
  }
  vec3 glowOf(float hot, vec3 place) {
    float high = smoothstep(${number(radiator.low)}, ${number(radiator.top)}, place.y);
    return 0.5 * hot * mix(vec3(1.0, 0.058, 0.0), vec3(1.0, 0.254, 0.009), high);
  }
`;

const noise = /* glsl */ `
  float chance(vec3 at) {
    return fract(sin(dot(at, vec3(12.9898, 78.233, 37.719))) * 43758.5453);
  }
  float uneven(vec3 at) {
    vec3 cell = floor(at), part = fract(at);
    part = part * part * (3.0 - 2.0 * part);
    vec4 low = vec4(chance(cell), chance(cell + vec3(1, 0, 0)), chance(cell + vec3(0, 1, 0)), chance(cell + vec3(1, 1, 0)));
    vec4 high = vec4(chance(cell + vec3(0, 0, 1)), chance(cell + vec3(1, 0, 1)), chance(cell + vec3(0, 1, 1)), chance(cell + vec3(1, 1, 1)));
    vec4 both = mix(low, high, part.z);
    vec2 row = mix(both.xz, both.yw, part.x);
    return mix(row.x, row.y, part.y);
  }
`;

interface Uniforms extends Record<string, IUniform> {
  behind: IUniform<FramebufferTexture>;
  size: IUniform<Vector2>;
  strength: IUniform<number>;
  seconds: IUniform<number>;
}

/**
 * The hot air over the radiator. It bends what stands behind it, so it is drawn
 * last and reads the finished picture, and bright streaks rise in it.
 */
export class HotAir {
  private readonly uniforms: Uniforms = {
    behind: { value: new FramebufferTexture(1, 1) },
    size: { value: new Vector2(1, 1) },
    strength: { value: 0 },
    seconds: { value: 0 },
  };
  private readonly scene = new Scene();

  constructor() {
    const sheet = new PlaneGeometry(radiator.right - radiator.left + 0.1, ceases - 0.08, 1, 24);
    sheet.translate((radiator.left + radiator.right) / 2, (ceases + 0.08) / 2, 0);
    const material = new ShaderMaterial({
      uniforms: this.uniforms,
      side: DoubleSide,
      transparent: true,
      depthWrite: false,
      vertexShader: /* glsl */ `
        varying vec3 place;
        varying float perMetre;
        void main() {
          place = position;
          place.z = ${number(-radiator.front + away)} + 0.1 * max(0.0, place.y - ${number(radiator.top)});
          vec4 seen = viewMatrix * vec4(place, 1.0);
          perMetre = projectionMatrix[1][1] * 0.5 / -seen.z;
          gl_Position = projectionMatrix * seen;
        }
      `,
      fragmentShader: /* glsl */ `
        uniform sampler2D behind;
        uniform vec2 size;
        uniform float strength, seconds;
        varying vec3 place;
        varying float perMetre;
        ${noise}
        void main() {
          float sides = smoothstep(${number(radiator.left - 0.05)}, ${number(radiator.left + 0.1)}, place.x) * smoothstep(${number(radiator.right + 0.05)}, ${number(radiator.right - 0.1)}, place.x);
          float heights = smoothstep(0.1, ${number(radiator.top)}, place.y) * smoothstep(${number(ceases)}, ${number(radiator.top + 0.1)}, place.y);
          float there = sides * heights * strength;
          vec3 waves = vec3(place.x * 13.0, seconds * 0.35, place.y * 4.2 - seconds * 2.6);
          vec2 bent = vec2(uneven(waves), uneven(waves + 31.7)) - 0.5;
          bent += 0.25 * (vec2(uneven(waves * 2.1 + 7.3), uneven(waves * 2.1 + 53.1)) - 0.5);
          vec2 at = gl_FragCoord.xy / size + bent * there * 0.06 * perMetre * vec2(size.y / size.x, 1.0);
          vec3 streaks = vec3(place.x * 17.0, seconds * 0.35, place.y * 1.9 - seconds * 1.5);
          float bright = smoothstep(0.5, 0.82, 0.68 * uneven(streaks) + 0.32 * uneven(streaks * 2.3 + 3.1));
          float glow = bright * there * smoothstep(1.45, ${number(radiator.top)}, place.y);
          vec3 tint = mix(vec3(1.0, 0.27, 0.05), vec3(1.0, 0.56, 0.2), smoothstep(1.3, ${number(radiator.top)}, place.y));
          vec3 seen = texture2D(behind, at).rgb;
          gl_FragColor = vec4(1.0 - (1.0 - seen) * (1.0 - 0.75 * glow * tint), 1.0);
        }
      `,
    });
    const air = new Mesh(sheet, material);
    air.frustumCulled = false;
    this.scene.add(air);
  }

  /** The canvas has another size now, in pixels. */
  resize(width: number, height: number): void {
    const { behind, size } = this.uniforms;
    if (size.value.x === width && size.value.y === height) return;
    behind.value.dispose();
    behind.value = new FramebufferTexture(width, height);
    behind.value.minFilter = behind.value.magFilter = LinearFilter;
    size.value.set(width, height);
  }

  /** Draws the air over the picture that has just been drawn. */
  draw(renderer: WebGLRenderer, camera: Camera, strength: number, seconds: number): void {
    if (strength <= 0) return;
    this.uniforms.strength.value = strength;
    this.uniforms.seconds.value = seconds;
    renderer.copyFramebufferToTexture(this.uniforms.behind.value);
    renderer.autoClear = false;
    renderer.render(this.scene, camera);
    renderer.autoClear = true;
  }
}
