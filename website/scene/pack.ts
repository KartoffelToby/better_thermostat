/**
 * Turns what `film.py` rendered into the files the page loads:
 *
 *     bun scene/pack.ts <folder> [shot...]
 *
 * Every frame gets the same finish, like at a colour grader: a little more
 * contrast, a soft glow around bright things and darker corners. Each shot
 * becomes a reel for wide windows, a clip for phones and one still picture for
 * visitors who do not want motion. The states of the model become the pictures
 * that stand on the page until the live model has loaded.
 */
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import sharp, { type Sharp } from "sharp";
import { frame as wide, squareFrom } from "../src/story/framing";
import { framesPerMove, pins } from "../src/story/pins";
import { chapterNames, framesPerShot, tellingFrame, type ChapterName } from "../src/story/timeline";
import { curved } from "./grade";
import { makeClip, makeReel, numbered } from "./video";

interface Recorded {
  shows: Record<string, number | string>;
  places: Record<string, [x: number, y: number]>;
}
type Notes = Record<ChapterName, { focus: number; frames: Recorded[] }>;

const [folder, ...chosen] = process.argv.slice(2);
if (!folder) throw new Error("Name the folder film.py wrote into: bun scene/pack.ts <folder>");
const story = resolve(import.meta.dir, "../src/story");
const film = join(story, "film");
const stills = join(story, "stills");
const clips = join(story, "clips");
const model = join(story, "model");
for (const place of [film, clips, model, join(stills, "details")]) mkdirSync(place, { recursive: true });

const brightest = 65535;
const glowsFrom = 0.8;
const glowStrength = 0.4;
const glowWidth = 1 / 70;
const cornersDarkerBy = 0.34;
const cornerCurve = 2.6;
const atOnce = 6;

const curve = Uint16Array.from({ length: brightest + 1 }, (_, value) => Math.round(curved(value / brightest) * brightest));

/** What shines brighter than `glowsFrom`, blurred. It needs 8 bits, because `linear` counts in the steps of its input. */
async function glowOf(source: Sharp, width: number, height: number): Promise<Buffer> {
  const tones = await source.clone().toColourspace("srgb").raw({ depth: "uchar" }).toBuffer();
  return sharp(tones, { raw: { width, height, channels: 3 } })
    .linear(1 / (1 - glowsFrom), (-255 * glowsFrom) / (1 - glowsFrom))
    .blur(height * glowWidth)
    .raw({ depth: "uchar" })
    .toBuffer();
}

/** The frames are sRGB already. Without `ignoreIcc`, sharp turns 16 bit pictures into Display P3 and the colours fade. */
async function finished(file: string): Promise<Sharp> {
  const source = sharp(file, { ignoreIcc: true }).removeAlpha();
  const { width, height } = await source.metadata();
  const tones = await source.clone().toColourspace("rgb16").raw({ depth: "ushort" }).toBuffer();
  const glow = await glowOf(source, width, height);
  const picture = new Uint16Array(tones.buffer, tones.byteOffset, tones.byteLength / 2);
  const reach = Math.hypot(width / 2, height / 2);
  for (let y = 0, at = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const corner = 1 - cornersDarkerBy * (Math.hypot(x - width / 2, y - height / 2) / reach) ** cornerCurve;
      for (let colour = 0; colour < 3; colour++, at++) {
        const light = picture[at]! / brightest;
        const lit = 1 - (1 - light) * (1 - (glowStrength * glow[at]!) / 255);
        picture[at] = curve[Math.round(lit * corner * brightest)]!;
      }
    }
  }
  return sharp(picture, { raw: { width, height, channels: 3 } }).toColourspace("rgb16");
}

async function asStill(picture: Sharp, width: number, file: string): Promise<void> {
  await picture.clone().toColourspace("srgb").resize(width).webp({ quality: 84 }).toFile(file);
}

async function inTurns<Item>(items: readonly Item[], work: (item: Item) => Promise<unknown>): Promise<void> {
  for (let start = 0; start < items.length; start += atOnce) await Promise.all(items.slice(start, start + atOnce).map(work));
}

const nameOf = (index: number): string => numbered.replace("%03d", String(index).padStart(3, "0"));
const kilobytes = (bytes: number): string => `${Math.round(bytes / 1024)} KB`;

async function packShot(name: ChapterName, focus: number): Promise<void> {
  const from = join(folder!, "frames", name);
  const files = readdirSync(from).filter((file) => /^\d+\.png$/.test(file)).sort();
  if (files.length !== framesPerShot) throw new Error(`The shot "${name}" has ${files.length} of ${framesPerShot} frames. Let film.py finish it.`);
  const graded = mkdtempSync(join(tmpdir(), `${name}-`));
  try {
    await inTurns(files, async (file) => (await finished(join(from, file))).png({ compressionLevel: 1 }).toFile(join(graded, file)));
    await asStill(sharp(join(graded, nameOf(tellingFrame)), { ignoreIcc: true }), 1280, join(stills, `${name}.webp`));
    const { reel, quality } = makeReel(graded);
    writeFileSync(join(film, `${name}.reel`), reel);
    console.log(`${name}, reel: ${kilobytes(reel.length)} at quality ${quality}`);
    if (name === "start") return;
    const clip = join(clips, `${name}.mp4`);
    makeClip(graded, Math.round(squareFrom(focus) * wide.width), clip);
    console.log(`${name}, clip: ${kilobytes(Bun.file(clip).size)}`);
  } finally {
    rmSync(graded, { recursive: true, force: true });
  }
}

const notes = JSON.parse(readFileSync(join(folder, "record.json"), "utf8")) as Notes;
for (const name of chapterNames.filter((shot) => chosen.length === 0 || chosen.includes(shot))) {
  await packShot(name, notes[name].focus);
}

for (const name of ["cold", "warm", "boost", "away", "sleep", "airing", "summer"]) {
  await asStill(await finished(join(folder, "states", `${name}.png`)), wide.width, join(model, `${name}.webp`));
}

for (const name of ["hub", "hub.de", "valve", "sensor", "window", "several", "cools", "degraded", "cared-for", "locked", "scheduled"]) {
  const picture = await finished(join(folder, "details", `${name}.png`));
  await asStill(picture, 1120, join(stills, "details", `${name}.webp`));
}

const rounded = (value: unknown): number => Math.round(Number(value) * 10000) / 10000;
const track = chapterNames.map((name) => {
  const { focus, frames } = notes[name];
  const pointedAt = [...new Set((pins[name] ?? []).map(({ place }) => place))];
  const way = (place: string, axis: 0 | 1) => frames.map(({ places }) => rounded(places[place]![axis]));
  const places = Object.fromEntries(pointedAt.map((place) => [place, { x: way(place, 0), y: way(place, 1) }]));
  return [name, { focus, sofa: frames.map(({ shows }) => rounded(shows["sofa"])), places }];
});
writeFileSync(join(film, "track.json"), `${JSON.stringify(Object.fromEntries(track))}\n`);

/** For the tests, which compare the labels with the film. One of `framesPerMove` frames is enough for that. */
const shown = chapterNames.map((name) => [name, notes[name].frames.filter((_, index) => index % framesPerMove === 0).map(({ shows }) => shows)]);
writeFileSync(join(film, "shown.json"), `${JSON.stringify(Object.fromEntries(shown))}\n`);
