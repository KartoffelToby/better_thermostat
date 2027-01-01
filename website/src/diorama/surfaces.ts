import { Color, DoubleSide, FrontSide, ShaderMaterial, Vector3, Vector4, type IUniform, type Side, type Texture } from "three";
import { heating } from "./heat";
import type { Mood } from "./mood";
import scene from "./model/scene.json";

/** Turns a place of the room, as Blender counts, into one of three.js. */
export const placed = ([x, y, z]: readonly number[]): Vector3 => new Vector3(x, z, -y!);

/** What all surfaces have in common. Most of it changes while the model is shown. */
export interface Shared extends Record<string, IUniform> {
  film: IUniform<Texture>;
  light: IUniform<Texture>;
  /** What the room looks like from its middle, all around. */
  mirrors: IUniform<Texture>;
  eye: IUniform<Vector3>;
  /** Where the whole picture starts on the canvas and how large it is, in pixels. */
  corners: IUniform<Vector4>;
  seconds: IUniform<number>;
  snow: IUniform<number>;
  day: IUniform<number>;
  draught: IUniform<number>;
  /** How strongly the radiator glows. */
  heat: IUniform<number>;
  studio: IUniform<Color>;
}

const { steps, reach } = scene.film;
const vector = (place: Vector3): string => `vec3(${place.toArray().map((value) => value.toFixed(4)).join(", ")})`;

/** Under this height the model is only seen as a mirror image in the polished floor of the studio. */
const base = scene.base.toFixed(3);

/** Like a film, it turns light into the colour on the screen, and like a lens it darkens the corners. */
const developing = /* glsl */ `
  uniform highp sampler3D film;
  uniform vec4 corners;
  vec3 developed(vec3 light) {
    vec3 at = clamp((log2(max(light, 1e-6)) - ${reach[0]!.toFixed(1)}) / ${(reach[1]! - reach[0]!).toFixed(1)}, 0.0, 1.0);
    vec3 color = texture(film, (at * ${(steps - 1).toFixed(1)} + 0.5) / ${steps.toFixed(1)}).rgb;
    vec2 fromMiddle = (gl_FragCoord.xy - corners.xy) / corners.zw - 0.5;
    float far = length(fromMiddle * vec2(16.0, 9.0)) / ${(Math.hypot(16, 9) / 2).toFixed(4)};
    float grain = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5;
    return color * (1.0 - 0.34 * pow(min(far, 1.0), 2.6)) + grain / 255.0;
  }
  float leftInTheFloor(float height) {
    float sunk = ${base} - height;
    return sunk < 0.0 ? 1.0 : 0.16 * exp(-1.1 * sunk);
  }
`;

const corners = [placed([-2.9, -0.95, 0]), placed([scene.right, scene.wall, 2.6])] as const;

/** Looks into the room along a ray. The picture was taken from the middle, so the ray first has to find the wall it ends at. */
const mirroring = /* glsl */ `
  uniform sampler2D mirrors;
  const vec3 roomLow = ${vector(corners[0].clone().min(corners[1]))};
  const vec3 roomHigh = ${vector(corners[0].clone().max(corners[1]))};
  bool isInside(vec3 at) {
    return all(greaterThan(at, roomLow - 0.02)) && all(lessThan(at, roomHigh + 0.02));
  }
  vec3 seenAlong(vec3 from, vec3 ray, float blur) {
    vec3 ways = (mix(roomLow, roomHigh, step(0.0, ray)) - from) / ray;
    vec3 way = normalize(from + ray * min(ways.x, min(ways.y, ways.z)) - ${vector(placed(scene.eye))});
    vec2 at = vec2(0.5 + atan(way.x, -way.z) / 6.28319, acos(clamp(way.y, -1.0, 1.0)) / 3.14159);
    return textureLod(mirrors, at, blur).rgb;
  }
`;

const vertexOfASurface = /* glsl */ `
  attribute vec2 uv1;
  attribute vec4 color;
  uniform float seconds, draught, snow;
  centroid varying vec2 onPaint, onLight;
  varying vec3 place, facing;
  varying vec4 finish;
  void main() {
    onPaint = uv;
    onLight = uv1;
    finish = color;
    facing = normalize(mat3(modelMatrix) * normal);
    vec3 at = (modelMatrix * vec4(position, 1.0)).xyz;
    #ifdef HANGS
      float loose = pow(clamp(1.0 - at.y / 2.36, 0.0, 1.0), 1.4) * draught;
      at.z += loose * (0.13 + 0.09 * sin(seconds * 2.3 + at.x * 4.0) + 0.04 * sin(seconds * 5.1 + at.x * 11.0));
      at.x -= loose * 0.07 * (1.0 + sin(seconds * 1.7 + at.y * 3.0));
    #endif
    #ifdef MELTS
      at.y = mix(at.y > 0.6 ? 0.963 : -0.12, at.y, snow);
    #endif
    place = at;
    gl_Position = projectionMatrix * viewMatrix * vec4(at, 1.0);
  }
`;

const fragmentOfASurface = /* glsl */ `
  ${developing}
  ${mirroring}
  #ifdef HEATS
    ${heating}
  #endif
  uniform sampler2D paint, light;
  uniform float snow;
  uniform vec3 eye, studio;
  centroid varying vec2 onPaint, onLight;
  varying vec3 place, facing;
  varying vec4 finish;

  const vec3 softbox = ${vector(placed([-6.5, -5.5, 8.5]))};
  const vec3 across = ${vector(placed([1.9, -1.6, 0]))};
  const vec3 up = ${vector(placed([0.9, 1.1, 1.5]))};

  vec3 gleamOfTheStudio(vec3 normal, vec3 toEye, float dull, vec3 colour) {
    vec3 ray = reflect(-toEye, normal);
    vec3 plane = cross(across, up);
    float far = dot(softbox - place, plane) / dot(ray, plane);
    vec3 beside = far > 0.0 ? place + ray * far - softbox : vec3(0.0);
    vec3 way = softbox - place
      + across * clamp(dot(beside, across) / dot(across, across), -1.0, 1.0)
      + up * clamp(dot(beside, up) / dot(up, up), -1.0, 1.0);
    float distance = length(way);
    way /= distance;
    vec3 between = normalize(way + toEye);
    float slope = dull * dull;
    float wide = slope * slope;
    float bend = dot(normal, between) * dot(normal, between) * (wide - 1.0) + 1.0;
    float view = max(dot(normal, toEye), 0.05), lit = max(dot(normal, way), 0.0);
    float rest = slope * 0.5;
    float hidden = 0.25 / ((view * (1.0 - rest) + rest) * (lit * (1.0 - rest) + rest));
    vec3 gleam = colour + (1.0 - colour) * pow(1.0 - max(dot(between, toEye), 0.0), 5.0);
    return studio * gleam * wide / (3.14159 * bend * bend) * hidden * lit / (distance * distance);
  }

  void main() {
    vec4 coat = texture2D(paint, onPaint);
    #ifdef CUT_OUT
      if (coat.a < 0.42) discard;
    #endif
    vec3 colour = coat.rgb;
    vec3 normal = normalize(gl_FrontFacing ? facing : -facing);
    vec3 lit = texture2D(light, onLight).rgb;
    float dull = clamp(finish.r, 0.16, 1.0), lacquer = finish.b;
    #ifdef SNOWED_ON
      float covered = snow * smoothstep(0.4, 0.75, SNOWED_ON);
      colour = mix(colour, vec3(0.8, 0.86, 1.0), covered);
      dull = mix(dull, 0.8, covered);
      lacquer *= 1.0 - covered;
    #endif
    vec3 shines = vec3(0.0);
    #ifdef HEATS
      float hot = heatAt(place);
      colour = heated(colour, hot);
      lit *= leftOfTheLamps(hot);
      shines = glowOf(hot, place);
    #endif
    vec3 toEye = normalize(eye - place);
    vec3 mirror = mix(vec3(0.04), colour, finish.g);
    float reached = smoothstep(0.0, 0.3, dot(lit, vec3(0.3, 0.6, 0.1)));
    vec3 gleam = gleamOfTheStudio(normal, toEye, mix(dull, 0.3, lacquer * 0.7), mirror) * reached;
    if (isInside(place)) {
      vec3 ray = reflect(-toEye, normal);
      float flatness = pow(1.0 - max(dot(normal, toEye), 0.0), 5.0);
      vec3 bare = mirror + (max(vec3(1.0 - dull), mirror) - mirror) * flatness;
      gleam += seenAlong(place, ray, 6.5 * dull) * bare * (1.0 - dull * dull);
      gleam += seenAlong(place, ray, 1.6) * lacquer * (0.05 + 0.95 * flatness);
    }
    gl_FragColor = vec4(developed((colour * lit + gleam + shines) * leftInTheFloor(place.y)), 1.0);
  }
`;

interface Surface {
  paint: Texture;
  side?: Side;
  /** Shader switches: `HANGS` sways in the draught, `MELTS` is snow, `SNOWED_ON` says how much a face looks up, `CUT_OUT` has holes, `HEATS` has the radiator in it. */
  defines?: Record<string, string>;
}

/** Something matt or shiny that the lamps light. Their light was calculated in Blender; what shines is added here, because it moves with the eye. */
export const surface = (shared: Shared, { paint, side = FrontSide, defines = {} }: Surface): ShaderMaterial =>
  new ShaderMaterial({ uniforms: { ...shared, paint: { value: paint } }, defines, side, vertexShader: vertexOfASurface, fragmentShader: fragmentOfASurface });

const placeAndFacing = /* glsl */ `
  attribute vec4 color;
  varying vec3 place, facing;
  varying vec4 finish;
  void main() {
    finish = color;
    facing = normalize(mat3(modelMatrix) * normal);
    place = (modelMatrix * vec4(position, 1.0)).xyz;
    gl_Position = projectionMatrix * viewMatrix * vec4(place, 1.0);
  }
`;

/**
 * Glass that bends light, and violet more than red. So everything behind an edge
 * gets a rainbow. It does not look at what really stands behind it, but at the
 * picture of the room, which nobody notices in something so small.
 */
export const glass = (shared: Shared): ShaderMaterial =>
  new ShaderMaterial({
    uniforms: shared,
    vertexShader: placeAndFacing,
    fragmentShader: /* glsl */ `
      ${developing}
      ${mirroring}
      uniform vec3 eye;
      varying vec3 place, facing;

      vec3 bent(vec3 normal, vec3 ray, float index, bool cut) {
        vec3 inside = refract(ray, normal, 1.0 / index);
        return cut ? reflect(inside, normalize(fract(abs(normal) * vec3(7.1, 5.3, 3.7)) - 0.5)) : inside;
      }

      void main() {
        vec3 normal = normalize(gl_FrontFacing ? facing : -facing);
        vec3 ray = normalize(place - eye);
        bool cut = distance(place, ${vector(placed(scene.crystal))}) < 0.09;
        float gleams = 0.05 + 0.95 * pow(1.0 - max(dot(normal, -ray), 0.0), 5.0);
        vec3 through = vec3(
          seenAlong(place, bent(normal, ray, 1.46, cut), 0.0).r,
          seenAlong(place, bent(normal, ray, 1.54, cut), 0.0).g,
          seenAlong(place, bent(normal, ray, 1.66, cut), 0.0).b
        );
        if (cut) through = through * 1.8 + 0.02;
        vec3 light = mix(through, seenAlong(place, reflect(ray, normal), 0.0), gleams);
        float dense = cut ? 0.92 : clamp(0.16 + gleams, 0.0, 0.8);
        gl_FragColor = vec4(developed(light), isInside(place) ? dense : 0.0);
      }
    `,
    transparent: true,
    depthWrite: false,
  });

/** A window pane: clear, but it mirrors the lit room when the eye looks at it from the side. */
export const pane = (shared: Shared): ShaderMaterial =>
  new ShaderMaterial({
    uniforms: shared,
    side: DoubleSide,
    vertexShader: placeAndFacing,
    fragmentShader: /* glsl */ `
      ${developing}
      ${mirroring}
      uniform vec3 eye;
      varying vec3 place, facing;
      void main() {
        vec3 ray = normalize(place - eye);
        vec3 normal = normalize(dot(facing, ray) < 0.0 ? facing : -facing);
        float gleams = 0.06 + 0.94 * pow(1.0 - max(dot(normal, -ray), 0.0), 5.0);
        vec3 room = seenAlong(vec3(place.xy, max(place.z, roomLow.z + 0.02)), reflect(ray, normal), 0.0);
        gl_FragColor = vec4(developed(ray.z < 0.0 ? room : vec3(0.05, 0.08, 0.14)), min(0.85, gleams * 1.4));
      }
    `,
    transparent: true,
    depthWrite: false,
  });

const placeOnly = /* glsl */ `
  varying vec3 place;
  void main() {
    place = (modelMatrix * vec4(position, 1.0)).xyz;
    gl_Position = projectionMatrix * viewMatrix * vec4(place, 1.0);
  }
`;

/** The painted sky at the end of the garden. From behind it is not there, so that nobody sees the back of the scenery. */
export const sky = (shared: Shared): ShaderMaterial =>
  new ShaderMaterial({
    uniforms: shared,
    side: FrontSide,
    vertexShader: placeOnly,
    fragmentShader: /* glsl */ `
      ${developing}
      uniform float day;
      varying vec3 place;
      void main() {
        float high = clamp(place.y / 1.7, 0.0, 1.0);
        vec3 evening = mix(vec3(0.045, 0.109, 0.3), vec3(0.005, 0.015, 0.065), high) * 0.9;
        vec3 noon = mix(vec3(0.686, 0.839, 1.0), vec3(0.159, 0.445, 0.855), high) * 1.6;
        gl_FragColor = vec4(developed(mix(evening, noon, day)), 1.0);
      }
    `,
  });

/** Something that gives off light of its own, in the colour that `scene/live.py` has written down for it. */
export const glowing = (shared: Shared, strength: IUniform<number>): ShaderMaterial =>
  new ShaderMaterial({
    uniforms: { ...shared, strength },
    side: DoubleSide,
    vertexShader: placeAndFacing,
    fragmentShader: /* glsl */ `
      ${developing}
      uniform float strength;
      varying vec4 finish;
      void main() {
        gl_FragColor = vec4(developed(finish.rgb * strength), 1.0);
      }
    `,
  });

const studioLight = new Color(1, 0.9, 0.8);
const moonLight = new Color(0.55, 0.7, 1);

/** How strongly the large lamp of the studio shines in a mood. At night it is the moon. */
export const studioIn = ({ lamps }: Mood): Color =>
  studioLight.clone().multiplyScalar(26 * lamps.studio).add(moonLight.clone().multiplyScalar(22 * lamps.moon));
