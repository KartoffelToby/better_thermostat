import { HalfFloatType, LinearFilter, LinearMipmapLinearFilter, Mesh, OrthographicCamera, PlaneGeometry, RepeatWrapping, ShaderMaterial, WebGLRenderTarget, type Texture, type WebGLRenderer } from "three";
import { lampNames, type LampName, type Mood } from "./mood";

/** One picture for each lamp: either a texture of its own, or a stripe of one that they share. */
interface Pictures {
  of: Record<LampName, Texture>;
  /** How many stripes a texture has. The lamps have them in the order of `scene.lamps`. */
  stripes: readonly string[];
  /** The value that white stands for in the picture of a lamp. */
  brightest: Record<LampName, number>;
}

interface Size {
  width: number;
  height: number;
}

const sum = lampNames.map((name) => `gather(${name}Light, ${name}, ${name}Stripe);`).join("\n      ");

/**
 * The light of the whole model, or what its mirrors show. Blender has calculated
 * it for every lamp alone. This adds the lamps up, each as strong as the mood
 * wants it. It only works when a lamp changes, and the surfaces read one picture
 * instead of eight.
 */
export class Lighting {
  private readonly target: WebGLRenderTarget;
  private readonly material: ShaderMaterial;
  private readonly sheet: Mesh;
  private readonly camera = new OrthographicCamera(-1, 1, 1, -1, 0, 1);

  /** `blurs` keeps smaller versions as well, from which dull mirrors read. */
  constructor(
    private readonly pictures: Pictures,
    { width, height }: Size,
    blurs = false,
  ) {
    this.target = new WebGLRenderTarget(width, height, {
      type: HalfFloatType,
      magFilter: LinearFilter,
      minFilter: blurs ? LinearMipmapLinearFilter : LinearFilter,
      generateMipmaps: blurs,
      wrapS: RepeatWrapping,
      depthBuffer: false,
    });
    const { of, stripes } = pictures;
    this.material = new ShaderMaterial({
      uniforms: Object.fromEntries(
        lampNames.flatMap((name) => [
          [name, { value: 0 }],
          [`${name}Light`, { value: of[name] }],
          [`${name}Stripe`, { value: Math.max(0, stripes.indexOf(name)) }],
        ]),
      ),
      vertexShader: /* glsl */ `
        varying vec2 at;
        void main() {
          at = uv;
          gl_Position = vec4(position.xy, 0.0, 1.0);
        }
      `,
      fragmentShader: /* glsl */ `
        uniform sampler2D ${lampNames.map((name) => `${name}Light`).join(", ")};
        uniform float ${lampNames.flatMap((name) => [name, `${name}Stripe`]).join(", ")};
        varying vec2 at;
        vec3 light = vec3(0.0);
        void gather(sampler2D picture, float strength, float stripe) {
          if (strength <= 0.0) return;
          vec3 root = texture2D(picture, vec2(at.x, (at.y + stripe) / ${Math.max(1, stripes.length).toFixed(1)})).rgb;
          light += root * root * root * strength;
        }
        void main() {
          ${sum}
          gl_FragColor = vec4(light, 1.0);
        }
      `,
      depthTest: false,
      depthWrite: false,
    });
    this.sheet = new Mesh(new PlaneGeometry(2, 2), this.material);
  }

  get texture(): Texture {
    return this.target.texture;
  }

  mix(renderer: WebGLRenderer, lamps: Mood["lamps"]): void {
    for (const name of lampNames) this.material.uniforms[name]!.value = lamps[name] * this.pictures.brightest[name];
    renderer.setRenderTarget(this.target);
    renderer.render(this.sheet, this.camera);
    renderer.setRenderTarget(null);
  }
}
