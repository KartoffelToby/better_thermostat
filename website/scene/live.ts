/**
 * Turns what `live.py` wrote into the files of the live model:
 *
 *     bun scene/live.ts <folder>
 *
 * The shapes are compressed with meshopt. The light of every lamp becomes a
 * picture of its own, which holds the cube root of the light, because the eye
 * sees small steps in the dark better than in the bright. The film table gets the
 * same contrast as the finished pictures of `pack.ts`.
 */
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { deflateSync } from "node:zlib";
import sharp, { type Sharp } from "sharp";
import { displays } from "../src/demo/living-room";
import { displaySheet } from "../src/diorama/display-sheet";
import { curved } from "./grade";

const [folder] = process.argv.slice(2);
if (!folder) throw new Error("Name the folder live.py wrote into: bun scene/live.ts <folder>");
const from = join(folder, "live");
const to = resolve(import.meta.dir, "../src/diorama/model");
mkdirSync(to, { recursive: true });

/** The share of the surface that may be brighter than white in the picture of the light: the inside of a lamp shade. */
const brighterThanWhite = 0.0002;
const mirrorWide = 512;
const pictureOfLight = { quality: 59, effort: 6, smartSubsample: true } as const;
const pictureOfColours = { quality: 82, effort: 6, smartSubsample: true } as const;

const numbersIn = (file: string): Float32Array => {
  const { buffer, byteOffset, byteLength } = readFileSync(join(from, file));
  return new Float32Array(buffer.slice(byteOffset, byteOffset + byteLength));
};

function brightestOf(light: Float32Array): number {
  const some = light.filter((_, index) => index % 16 === 0).sort();
  return some[Math.floor(some.length * (1 - brighterThanWhite))]!;
}

/** Makes what is too bright darker without a change of its hue. */
function withinReach(light: Float32Array, brightest: number): Float32Array {
  return light.map((value, at) => {
    const pixel = at - (at % 3);
    const most = Math.max(light[pixel]!, light[pixel + 1]!, light[pixel + 2]!, brightest);
    return Math.max(0, value) / most;
  });
}

/** Blender writes the lowest row first. */
async function packLight(name: string): Promise<number> {
  const light = numbersIn(`light-${name}.f32`);
  const side = Math.sqrt(light.length / 3);
  const brightest = brightestOf(light);
  const stored = Uint8Array.from(withinReach(light, brightest), (value) => Math.round(255 * Math.cbrt(value)));
  await sharp(stored, { raw: { width: side, height: side, channels: 3 } })
    .flip()
    .webp(pictureOfLight)
    .toFile(join(to, `light-${name}.webp`));
  return brightest;
}

const packColours = (name: string, finish: (picture: Sharp) => Sharp = (picture) => picture) =>
  finish(sharp(join(from, `${name}.png`))).webp(pictureOfColours).toFile(join(to, `${name}.webp`));

/** Lays all pictures of the display on one sheet. */
async function packDisplays(): Promise<void> {
  const [width, height] = [400, 250];
  const { columns, rows } = displaySheet;
  const pictures = displays.map(async (shows, index) => ({
    input: await sharp(join(folder!, `screen-${shows}.png`)).resize(width, height).toBuffer(),
    left: (index % columns) * width,
    top: Math.floor(index / columns) * height,
  }));
  await sharp({ create: { width: columns * width, height: rows * height, channels: 3, background: "#111" } })
    .composite(await Promise.all(pictures))
    .webp(pictureOfColours)
    .toFile(join(to, "screen.webp"));
}

function packFilm(): void {
  const table = numbersIn("film.f32");
  const opaque = 255;
  const colours = Uint8Array.from({ length: (table.length / 3) * 4 }, (_, at) =>
    at % 4 === 3 ? opaque : Math.round(255 * curved(Math.min(1, Math.max(0, table[Math.floor(at / 4) * 3 + (at % 4)]!)))),
  );
  writeFileSync(join(to, "film.bin"), deflateSync(colours, { level: 9 }));
}

function packShapes(): void {
  const packed = spawnSync(
    "bunx",
    ["@gltf-transform/cli@4.5.1", "meshopt", join(from, "room.glb"), join(to, "room.glb"), "--level", "high", "--quantize-texcoord", "14"],
    { stdio: "inherit" },
  );
  if (packed.status !== 0) throw new Error("gltf-transform could not compress the model.");
}

packShapes();
packFilm();
await Promise.all(["paint", "floor", "bricks", "leaves", "needles"].map((name) => packColours(name)));
await packDisplays();
await packColours("sticker", (picture) => picture.resize(128));
/** Puts the views around the room on top of each other, in the order of the lamps. They get the same treatment as the light. */
async function packMirrors(lamps: string[]): Promise<Record<string, number>> {
  const views = lamps.map((name) => numbersIn(`mirror-${name}.f32`));
  const most = views.map(brightestOf);
  const stored = views.flatMap((view, index) => [...upright(withinReach(view, most[index]!), mirrorWide * 3)].map((value) => Math.round(255 * Math.cbrt(value))));
  await sharp(Uint8Array.from(stored), { raw: { width: mirrorWide, height: (mirrorWide / 2) * lamps.length, channels: 3 } })
    .webp({ quality: 82, effort: 6, smartSubsample: true })
    .toFile(join(to, "mirrors.webp"));
  return Object.fromEntries(lamps.map((name, index) => [name, most[index]!]));
}

/** Turns the rows around, because Blender writes the lowest one first. */
function upright(numbers: Float32Array, row: number): Float32Array {
  const turned = new Float32Array(numbers.length);
  for (let at = 0; at < numbers.length; at += row) turned.set(numbers.subarray(at, at + row), numbers.length - at - row);
  return turned;
}

const lamps = [...new Bun.Glob("light-*.f32").scanSync(from)].map((file) => file.slice("light-".length, -".f32".length)).sort();
const brightest = Object.fromEntries(await Promise.all(lamps.map(async (name) => [name, await packLight(name)] as const)));
const scene = JSON.parse(readFileSync(join(from, "scene.json"), "utf8")) as object;
writeFileSync(join(to, "scene.json"), `${JSON.stringify({ ...scene, lamps, brightest, mirrors: await packMirrors(lamps) })}\n`);

for (const file of new Bun.Glob("*").scanSync(to)) console.log(`${file}: ${Math.round(statSync(join(to, file)).size / 1024)} KB`);
