import {
  Color,
  Data3DTexture,
  DoubleSide,
  Group,
  LinearFilter,
  LinearMipmapLinearFilter,
  Mesh,
  MeshBasicMaterial,
  NoColorSpace,
  PerspectiveCamera,
  RepeatWrapping,
  Scene,
  SRGBColorSpace,
  Texture,
  Vector3,
  Vector4,
  WebGLRenderer,
  type Material,
  type Object3D,
} from "three";
import { MeshoptDecoder } from "three/addons/libs/meshopt_decoder.module.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { displays, type Display } from "../demo/living-room";
import { frame, type Size } from "../story/framing";
import { coldAir, halo, signal, snowfall, warmAir } from "./air";
import { displaySheet } from "./display-sheet";
import { brightestGlow, HotAir } from "./heat";
import { Lighting } from "./lighting";
import bricks from "./model/bricks.webp?url";
import film from "./model/film.bin?url";
import floor from "./model/floor.webp?url";
import leaves from "./model/leaves.webp?url";
import eveningLight from "./model/light-evening.webp?url";
import heatLight from "./model/light-heat.webp?url";
import lampLight from "./model/light-lamp.webp?url";
import moonLight from "./model/light-moon.webp?url";
import rainbowLight from "./model/light-rainbow.webp?url";
import skyLight from "./model/light-sky.webp?url";
import studioLight from "./model/light-studio.webp?url";
import sunLight from "./model/light-sun.webp?url";
import mirrors from "./model/mirrors.webp?url";
import needles from "./model/needles.webp?url";
import paint from "./model/paint.webp?url";
import room from "./model/room.glb?url";
import scene from "./model/scene.json";
import screen from "./model/screen.webp?url";
import sticker from "./model/sticker.webp?url";
import { partNames, type PartName } from "./parts";
import { lampNames, type LampName, type Mood } from "./mood";
import { glass, glowing, pane, placed, sky, studioIn, surface, type Shared } from "./surfaces";
import type { Angle } from "./turn";
import { cameraAt, cutOut, fieldOfView } from "./view";

const lightOf: Record<LampName, string> = {
  lamp: lampLight,
  heat: heatLight,
  sky: skyLight,
  studio: studioLight,
  moon: moonLight,
  sun: sunLight,
  rainbow: rainbowLight,
  evening: eveningLight,
};
const colours = { paint, floor, bricks, leaves, needles, screen, sticker };

const widestWing = 70;
/** How deep the grass goes down while snow lies on it, so that no blade looks out. */
const underTheSnow = 0.12;
const metresToFade = 3;

async function pictureAt(address: string, options: ImageBitmapOptions = {}): Promise<ImageBitmap> {
  const answer = await fetch(address);
  if (!answer.ok) throw new Error(`${address}: ${answer.status}`);
  return createImageBitmap(await answer.blob(), { premultiplyAlpha: "none", colorSpaceConversion: "none", ...options });
}

async function colourAt(address: string, sharpest: number): Promise<Texture> {
  const texture = new Texture(await pictureAt(address));
  Object.assign(texture, { colorSpace: SRGBColorSpace, wrapS: RepeatWrapping, wrapT: RepeatWrapping, minFilter: LinearMipmapLinearFilter, anisotropy: sharpest, flipY: false, needsUpdate: true });
  return texture;
}

async function lightAt(address: string, side: number | undefined): Promise<Texture> {
  const smaller = side ? { resizeWidth: side, resizeHeight: side, resizeQuality: "medium" as const } : {};
  const texture = new Texture(await pictureAt(address, smaller));
  Object.assign(texture, { colorSpace: NoColorSpace, minFilter: LinearFilter, generateMipmaps: false, flipY: false, needsUpdate: true });
  return texture;
}

async function filmAt(address: string): Promise<Data3DTexture> {
  const answer = await fetch(address);
  if (!answer.ok) throw new Error(`${address}: ${answer.status}`);
  const { steps } = scene.film;
  const colours = await new Response(answer.body!.pipeThrough(new DecompressionStream("deflate"))).arrayBuffer();
  const table = new Data3DTexture(new Uint8Array(colours), steps, steps, steps);
  Object.assign(table, { minFilter: LinearFilter, magFilter: LinearFilter, needsUpdate: true });
  return table;
}

const everyOf = async <Name extends string, Result>(names: readonly Name[], load: (name: Name) => Promise<Result>) =>
  Object.fromEntries(await Promise.all(names.map(async (name) => [name, await load(name)] as const))) as Record<Name, Result>;

interface Wish {
  canvas: OffscreenCanvas;
  /** A side of the light pictures in pixels, for a device with little memory. */
  lightSide?: number;
}

const orderly = new Color(1, 0.6, 0.22);
const above = ([x, y, z]: readonly number[]): [number, number, number] => [x!, y! - 0.02, z! + 0.06];

function lightingOf(lights: Record<LampName, Texture>): Lighting {
  const { width } = lights.lamp.image as ImageBitmap;
  return new Lighting({ of: lights, stripes: [], brightest: scene.brightest }, { width, height: width });
}

function mirrorsOf(around: Texture): Lighting {
  const { width } = around.image as ImageBitmap;
  const of = Object.fromEntries(lampNames.map((name) => [name, around])) as Record<LampName, Texture>;
  return new Lighting({ of, stripes: scene.lamps, brightest: scene.mirrors }, { width, height: width / 2 }, true);
}

/** The parts that are large enough to be seen in the polished floor under the model. */
const mirroredInTheFloor: readonly PartName[] = ["room", "bricks", "snow", "grass"];

/** The model once more, upside down under itself. The surfaces make it dark, so that it looks like a mirror image. */
function inTheFloor(model: Object3D): Object3D {
  const image = new Group();
  image.add(...mirroredInTheFloor.map((name) => model.getObjectByName(name)!.clone()));
  image.scale.y = -1;
  image.position.y = 2 * scene.base;
  return image;
}

/** The living room in three dimensions. It shows one mood from one side at a time. */
export class Stage {
  private readonly scene = new Scene();
  private readonly camera = new PerspectiveCamera(fieldOfView, frame.width / frame.height, 1, 60);
  private readonly wing = new Group();
  private readonly grass: Object3D;
  private readonly grassStands: number;
  private readonly below: Object3D;
  private readonly drifts = {
    warmAir: [warmAir()],
    draught: [coldAir()],
    snowfall: [snowfall()],
    orders: [signal(above(scene.sensor), above(scene.hub), 0.34, orderly), signal(above(scene.hub), scene.valve, 0.3, orderly)],
    reports: [signal(scene.contact, above(scene.hub), 0.16, new Color(0.35, 0.7, 1))],
  };
  private readonly shining = { lights: { value: 1 }, report: { value: 0 }, lantern: { value: 0 } };
  private readonly lampHalo = halo(scene.lamp, new Color(1, 0.6, 0.26), 1.5);
  private readonly lanternHalo = halo(scene.lantern, new Color(1, 0.55, 0.2), 0.7);
  private readonly shared: Shared;
  private readonly hotAir = new HotAir();
  private readonly display: Texture;
  private mixed = "";

  static async load(wish: Wish): Promise<Stage> {
    const renderer = new WebGLRenderer({ canvas: wish.canvas, antialias: true, powerPreference: "high-performance" });
    try {
      const sharpest = Math.min(8, renderer.capabilities.getMaxAnisotropy());
      const [model, table, paints, lights, around] = await Promise.all([
        new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync(room),
        filmAt(film),
        everyOf(Object.keys(colours) as (keyof typeof colours)[], (name) => colourAt(colours[name], sharpest)),
        everyOf(lampNames, (name) => lightAt(lightOf[name], wish.lightSide)),
        lightAt(mirrors, undefined),
      ]);
      return new Stage(renderer, model.scene, table, paints, lightingOf(lights), mirrorsOf(around));
    } catch (reason) {
      renderer.dispose();
      throw reason;
    }
  }

  private constructor(
    private readonly renderer: WebGLRenderer,
    model: Object3D,
    table: Data3DTexture,
    paints: Record<keyof typeof colours, Texture>,
    private readonly lighting: Lighting,
    private readonly mirrors: Lighting,
  ) {
    this.shared = {
      film: { value: table },
      light: { value: lighting.texture },
      mirrors: { value: mirrors.texture },
      eye: { value: new Vector3() },
      corners: { value: new Vector4() },
      seconds: { value: 0 },
      snow: { value: 1 },
      day: { value: 0 },
      draught: { value: 0 },
      heat: { value: 0 },
      studio: { value: new Color() },
    };
    this.display = paints.screen;
    this.display.repeat.set(1 / displaySheet.columns, 1 / displaySheet.rows);
    this.dress(model, paints);
    this.grass = model.getObjectByName("grass")!;
    this.grassStands = this.grass.position.y;
    this.below = inTheFloor(model);
    this.scene.add(this.below, model, this.wing, ...this.airs());
  }

  /** Gives every part its surface and hangs the window's wing on its hinge. */
  private dress(model: Object3D, paints: Record<keyof typeof colours, Texture>): void {
    const { shared } = this;
    const clear = pane(shared);
    const inside = surface(shared, { paint: paints.paint });
    const looks: Record<PartName, Material> = {
      room: surface(shared, { paint: paints.paint, defines: { HEATS: "" } }),
      wing: inside,
      window: inside,
      grass: inside,
      cloth: surface(shared, { paint: paints.paint, side: DoubleSide, defines: { HANGS: "" } }),
      shade: surface(shared, { paint: paints.paint, side: DoubleSide }),
      garden: surface(shared, { paint: paints.paint, defines: { SNOWED_ON: "normal.y" } }),
      snow: surface(shared, { paint: paints.paint, side: DoubleSide, defines: { MELTS: "" } }),
      floor: surface(shared, { paint: paints.floor }),
      bricks: surface(shared, { paint: paints.bricks, side: DoubleSide }),
      leaves: surface(shared, { paint: paints.leaves, side: DoubleSide, defines: { CUT_OUT: "" } }),
      needles: surface(shared, { paint: paints.needles, side: DoubleSide, defines: { CUT_OUT: "", SNOWED_ON: "abs(normal.y)" } }),
      scenery: sky(shared),
      lantern: glowing(shared, this.shining.lantern),
      glass: clear,
      "wing glass": clear,
      crystal: glass(shared),
      lights: glowing(shared, this.shining.lights),
      report: glowing(shared, this.shining.report),
      sticker: new MeshBasicMaterial({ map: paints.sticker, transparent: true }),
      screen: new MeshBasicMaterial({ map: paints.screen }),
    };
    model.updateMatrixWorld(true);
    this.wing.position.copy(placed(scene.hinge));
    this.wing.updateMatrixWorld(true);
    for (const name of partNames) {
      const part = model.getObjectByName(name.replace(" ", "_"));
      if (!(part instanceof Mesh)) throw new Error(`The model has no "${name}". Make it again with website/scene/live.py.`);
      part.material = looks[name];
      if (name.startsWith("wing")) this.wing.attach(part);
    }
  }

  private airs(): ReturnType<typeof snowfall>[] {
    return [...Object.values(this.drifts).flat(), this.lampHalo, this.lanternHalo];
  }

  resize(box: Size, sharpness: number): void {
    const { width, height, left, top } = cutOut(box);
    this.renderer.setPixelRatio(sharpness);
    this.renderer.setSize(box.width, box.height, false);
    this.camera.setViewOffset(width, height, left, top, box.width, box.height);
    const beside = left + scene.camera.aside * width;
    this.shared.corners.value.set(-beside * sharpness, (box.height + top - height) * sharpness, width * sharpness, height * sharpness);
    for (const air of this.airs()) air.material.uniforms.sharpness.value = (box.height * sharpness) / 2;
    const { width: across, height: down } = this.renderer.domElement;
    this.hotAir.resize(across, down);
  }

  show(mood: Mood, angle: Angle, seconds: number): void {
    this.look(angle);
    this.light(mood);
    const { shared, wing } = this;
    shared.seconds.value = seconds;
    shared.snow.value = mood.snow;
    shared.day.value = mood.day;
    shared.draught.value = mood.draught;
    shared.heat.value = brightestGlow * mood.warmAir;
    this.turnOn(mood.display);
    this.grass.position.y = this.grassStands - underTheSnow * mood.snow;
    wing.rotation.y = (mood.window * widestWing * Math.PI) / 180;
    for (const name of Object.keys(this.drifts) as (keyof typeof this.drifts)[]) {
      for (const air of this.drifts[name]) {
        const { uniforms } = air.material;
        uniforms.strength.value = mood[name];
        uniforms.seconds.value = seconds;
        air.visible = mood[name] > 0;
      }
    }
    this.below.visible = mood.snow === 1 || mood.snow === 0;
    this.shining.report.value = 0.3 + 14 * mood.reports;
    this.shining.lantern.value = 9 * mood.lamps.evening;
    this.lampHalo.material.uniforms.strength.value = 0.3 * mood.lamps.lamp * this.looksIn();
    this.lanternHalo.material.uniforms.strength.value = 0.5 * mood.lamps.evening;
    this.renderer.render(this.scene, this.camera);
    this.hotAir.draw(this.renderer, this.camera, mood.warmAir, seconds);
  }

  /** All pictures of the display are on one sheet. This moves the wanted one into sight. */
  private turnOn(shows: Display): void {
    const place = displays.indexOf(shows);
    const { columns, rows } = displaySheet;
    this.display.offset.set((place % columns) / columns, Math.floor(place / columns) / rows);
  }

  /** Waits until the graphics card has really drawn. The first picture takes longest, and until then the canvas is black. */
  finish(): void {
    const card = this.renderer.getContext();
    card.readPixels(0, 0, 1, 1, card.RGBA, card.UNSIGNED_BYTE, new Uint8Array(4));
  }

  /** How much the camera sees of the room, from 0 behind the walls to 1 in front of them. The light around the lamp ends there too. */
  private looksIn(): number {
    const { x, z } = this.camera.position;
    const inFrontOf = (metres: number) => Math.min(1, Math.max(0, metres / metresToFade));
    return inFrontOf(scene.right - x) * inFrontOf(z + scene.wall);
  }

  private look(angle: Angle): void {
    const { at, aim } = cameraAt(angle);
    this.camera.position.copy(placed(at));
    this.camera.lookAt(placed(aim));
    this.shared.eye.value.copy(this.camera.position);
  }

  private light(mood: Mood): void {
    const wanted = JSON.stringify([mood.lamps, mood.day]);
    if (wanted === this.mixed) return;
    this.mixed = wanted;
    this.lighting.mix(this.renderer, mood.lamps);
    this.mirrors.mix(this.renderer, mood.lamps);
    this.shared.studio.value = studioIn(mood);
  }
}
