import { AdditiveBlending, BufferAttribute, BufferGeometry, Color, Points, ShaderMaterial, type IUniform } from "three";
import scene from "./model/scene.json";

const { window: hole, radiator } = scene;

/** What drifts through the air. The graphics card moves it, so the number of grains costs the processor nothing. */
interface Drift {
  count: number;
  colour: Color;
  /** How large a grain is, in metres. */
  size: number;
  /** GLSL that sets `at` to the place of a grain, as Blender counts, from its `chance` and `seconds`. It can also change `shown`, `large` and how much `closer` to the eye the grain is. */
  way: string;
  /** GLSL that says how bright a grain is, `far` from its middle. */
  fades?: string;
}

type Air = Points<BufferGeometry, ShaderMaterial & { uniforms: { strength: IUniform<number>; seconds: IUniform<number>; sharpness: IUniform<number> } }>;

const smallestGrain = 1.5;

/** Four numbers from 0 to 1 for each grain, always the same ones, so that nothing jumps when the page loads again. */
function chances(count: number): Float32Array {
  let seed = 7;
  return Float32Array.from({ length: count * 4 }, () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 2 ** 32;
  });
}

function drift({ count, colour, size, way, fades = "smoothstep(1.0, 0.3, far)" }: Drift): Air {
  const grains = new BufferGeometry();
  grains.setAttribute("position", new BufferAttribute(new Float32Array(count * 3), 3));
  grains.setAttribute("chance", new BufferAttribute(chances(count), 4));
  const material = new ShaderMaterial({
    uniforms: { strength: { value: 0 }, seconds: { value: 0 }, sharpness: { value: 1 }, colour: { value: colour } },
    vertexShader: /* glsl */ `
      attribute vec4 chance;
      uniform float strength, seconds, sharpness;
      varying float seen;
      void main() {
        vec3 at = vec3(0.0);
        float shown = step(chance.w, strength) * smoothstep(0.0, 0.15, strength);
        float large = 0.6 + 0.8 * chance.w;
        float closer = 0.0;
        ${way}
        vec3 place = (viewMatrix * vec4(at.x, at.z, -at.y, 1.0)).xyz;
        place *= 1.0 - closer / length(place);
        gl_Position = projectionMatrix * vec4(place, 1.0);
        float pixels = ${size.toFixed(4)} * large * projectionMatrix[1][1] * sharpness / -place.z;
        gl_PointSize = max(pixels, ${smallestGrain.toFixed(1)});
        seen = shown * min(1.0, pixels / ${smallestGrain.toFixed(1)});
      }
    `,
    fragmentShader: /* glsl */ `
      uniform vec3 colour;
      varying float seen;
      void main() {
        float far = 2.0 * length(gl_PointCoord - 0.5);
        gl_FragColor = vec4(colour * seen * ${fades}, 1.0);
      }
    `,
    blending: AdditiveBlending,
    depthWrite: false,
    transparent: true,
  });
  const air = new Points(grains, material) as unknown as Air;
  air.frustumCulled = false;
  return air;
}

const number = (value: number): string => value.toFixed(3);

/** Rises above the radiator, runs along the ceiling and comes down on the sofa. */
export const warmAir = (): Air =>
  drift({
    count: 520,
    colour: new Color(1, 0.42, 0.1),
    size: 0.021,
    way: /* glsl */ `
      float share = fract(chance.x + seconds * mix(0.03, 0.06, chance.y));
      vec3 start = vec3(mix(${number(radiator.left)}, ${number(radiator.right)}, chance.z), 3.37, 0.72);
      vec3 stations[6] = vec3[6](start, start + vec3(0.2, -0.3, 1.1), vec3(0.8, 2.4, 2.0), vec3(1.8, 1.6, 1.65), vec3(2.1, 0.9, 0.9), vec3(0.9, 0.5, 0.4));
      float station = share * 4.999;
      int index = int(station);
      vec3 spread = vec3(chance.y - 0.5, chance.w - 0.5, fract(chance.x * 7.3) - 0.5) * vec3(1.3, 1.3, 0.8);
      at = mix(stations[index], stations[index + 1], smoothstep(0.0, 1.0, fract(station))) + spread * min(1.0, 2.5 * share);
      at += 0.05 * vec3(sin(seconds * 0.7 + chance.x * 40.0), cos(seconds * 0.6 + chance.y * 40.0), 0.0);
      shown *= smoothstep(0.0, 0.06, share) * smoothstep(1.0, 0.7, share);
    `,
  });

/** Blows in through the open window, sinks and spreads over the floor. */
export const coldAir = (): Air =>
  drift({
    count: 420,
    colour: new Color(0.5, 0.75, 1),
    size: 0.02,
    way: /* glsl */ `
      float share = fract(chance.x + seconds * mix(0.12, 0.26, chance.y));
      vec3 start = vec3(mix(${number((hole.left + hole.right) / 2)}, ${number(hole.right - 0.08)}, chance.z), 3.7, mix(${number(hole.low + 0.06)}, ${number(hole.top - 0.08)}, fract(chance.y * 9.1)));
      vec3 curl = 0.14 * share * vec3(sin(5.0 * share + 6.0 * chance.y), 0.0, cos(4.0 * share + 6.0 * chance.z));
      at = start + vec3((-0.55 + 1.6 * (chance.w - 0.5)) * share, -2.5 * share, -(start.z - 0.12) * pow(share, 1.3)) + curl;
      shown *= smoothstep(0.0, 0.05, share) * smoothstep(1.0, 0.6, share);
    `,
  });

export const snowfall = (): Air =>
  drift({
    count: 800,
    colour: new Color(0.72, 0.82, 1),
    size: 0.017,
    way: /* glsl */ `
      float fallen = fract(chance.z + seconds * mix(0.13, 0.22, chance.w));
      at = vec3(-2.8 + 6.1 * chance.x + 0.09 * sin(seconds * 1.1 + chance.y * 30.0), 3.95 + 1.3 * chance.y, 3.0 * (1.0 - fallen));
      shown *= smoothstep(0.0, 0.12, fallen) * smoothstep(1.0, 0.95, fallen);
    `,
  });

/** Runs in a high arc from one device to the other, like the radio signal that nobody sees. */
export const signal = (from: readonly number[], to: readonly number[], height: number, colour: Color): Air =>
  drift({
    count: 34,
    colour,
    size: 0.034,
    way: /* glsl */ `
      float share = fract(chance.x * 0.12 + floor(chance.z * 6.0) / 6.0 + seconds * 0.42);
      at = mix(vec3(${from.map(number).join(", ")}), vec3(${to.map(number).join(", ")}), share);
      float lift = 4.0 * share * (1.0 - share);
      at += vec3(0.0, -0.16 * lift, ${number(height)} * lift);
      shown = strength * smoothstep(0.0, 0.06, share) * smoothstep(1.0, 0.94, share);
      large = 1.0 - chance.x * 0.7;
    `,
  });

/** The soft light around a lamp, which a real lens would show. It stands a little closer to the eye than the lamp, so that no wall cuts it. */
export const halo = (place: readonly number[], colour: Color, size: number): Air =>
  drift({
    count: 1,
    colour,
    size,
    way: /* glsl */ `
      at = vec3(${place.map(number).join(", ")});
      large = 1.0;
      closer = 0.55;
      shown = strength;
    `,
    fades: "pow(max(0.0, 1.0 - far), 2.5)",
  });
