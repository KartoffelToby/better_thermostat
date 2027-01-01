import { expect, test } from "bun:test";
import { join } from "node:path";
import { evening } from "../src/demo/living-room";
import shown from "../src/story/film/shown.json";
import { inBox } from "../src/story/framing";
import { languageCodes } from "../src/language/languages";
import { framesPerMove, pins, shownWithin } from "../src/story/pins";
import { codec, keyBefore, readReel, type Frame } from "../src/story/reel";
import { chapterNames, framesPerShot, tellingFrame, type ChapterName } from "../src/story/timeline";
import { wayOf } from "../src/story/track";

const film = join(import.meta.dir, "../src/story/film");
const last = framesPerShot - 1;
const comfortable = 21;

const reelOf = (name: ChapterName) => Bun.file(join(film, `${name}.reel`));
const framesOf = (name: ChapterName): Promise<Frame[]> => Array.fromAsync(readReel(reelOf(name).stream()));
const allPins = chapterNames.flatMap((chapter) => (pins[chapter] ?? []).map((pin) => ({ chapter, ...pin })));
const atShare = (chapter: ChapterName, share: number) => shown[chapter][Math.round((share * last) / framesPerMove)]!;

test("every shot has all its frames", async () => {
  for (const name of chapterNames) {
    const frames = await framesOf(name);
    expect(new Set(frames.map(({ index }) => index)).size).toBe(framesPerShot);
    expect(frames.map(({ index }) => index)).toEqual(Array.from({ length: framesPerShot }, (_, index) => index));
  }
});

test("a shot stays small enough to load while the visitor reads the one before", () => {
  for (const name of chapterNames) expect(reelOf(name).size).toBeLessThan(2_000_001);
});

/** The kinds of the pieces that a frame of H.264 consists of. Each stands behind the bytes 0, 0, 1. */
function kindsIn(data: Uint8Array): number[] {
  const kinds: number[] = [];
  for (let at = 0; at + 3 < data.length; at++) {
    if (data[at] === 0 && data[at + 1] === 0 && data[at + 2] === 1) kinds.push(data[at + 3]! & 31);
  }
  return kinds;
}
const kind = { standsAlone: 5, setup: 7 };

test("the film can be wound to any place, because every key stands on its own", async () => {
  for (const { index, data } of await framesOf("start")) {
    expect(kindsIn(data).includes(kind.standsAlone)).toBe(keyBefore(index) === index);
  }
});

test("the film is what the page tells the browser's decoder", async () => {
  for (const name of chapterNames) {
    const [{ data }] = (await framesOf(name)) as [Frame];
    const setup = Buffer.from(data).indexOf(Buffer.from([0, 0, 1, 0x67])) + 4;
    expect(`avc1.${Buffer.from(data.subarray(setup, setup + 3)).toString("hex")}`).toBe(codec);
  }
});

test("a label with a temperature says what the film shows at that moment", () => {
  const measured = allPins.filter(({ value }) => value.en.endsWith("°C"));
  expect(measured.length).toBeGreaterThan(3);
  for (const pin of measured) {
    const { valve_shows, sofa } = atShare(pin.chapter, tellingFrame / last);
    const degrees = { valve: Number(valve_shows), sofa: Math.round(sofa), outside: evening.outdoor }[pin.place as "valve" | "sofa" | "outside"];
    for (const language of languageCodes) expect(`${pin.chapter}: ${pin.value[language].replace("−", "-")}`).toBe(`${pin.chapter}: ${degrees} °C`);
  }
});

test("every label is fully visible in the still picture of its chapter", () => {
  for (const pin of allPins) expect(shownWithin(pin, tellingFrame / last)).toBe(1);
});

type Pin = (typeof allPins)[number];

const framesWith = (pin: Pin): number[] =>
  Array.from({ length: framesPerShot }, (_, frame) => frame).filter((frame) => shownWithin(pin, frame / last) > 0);

function isSeen({ chapter, place }: Pin, frame: number, screen: { width: number; height: number }): boolean {
  const way = wayOf(chapter, place);
  const [x, y] = inBox([way.x[frame]!, way.y[frame]!], screen);
  return Math.min(x, y, screen.width - x, screen.height - y) >= 0;
}

test("a label points into the picture on every screen while it is visible", () => {
  const stages = [[1024, 704], [1280, 736], [1440, 836], [1920, 1016], [2560, 1376]] as const;
  const screens = stages.map(([width, height]) => ({ width, height }));
  const outside = allPins.flatMap((pin) =>
    framesWith(pin).flatMap((frame) => screens.filter((screen) => !isSeen(pin, frame, screen)).map((screen) => ({ ...pin, frame, screen }))),
  );
  expect(outside).toEqual([]);
});

test("the thermostat on the radiator reads a warm room while the sofa is cold", () => {
  const { valve_shows, sofa } = atShare("hot-spot", 0.8);
  expect(Number(valve_shows)).toBeGreaterThan(comfortable);
  expect(sofa).toBeLessThan(comfortable - 1);
});

test("the valve shuts before the sofa is warm, and the water behind it gets cold", () => {
  expect(atShare("valve-shuts", 0.2).open).toBe(1);
  expect(atShare("valve-shuts", 0.4).flow).toBeGreaterThan(atShare("valve-shuts", 0.2).flow);
  const shut = atShare("valve-shuts", 1);
  expect(shut).toMatchObject({ open: 0, behind: 0 });
  expect(shut.flow).toBeCloseTo(atShare("valve-shuts", 0.7).flow);
  expect(shut.sofa).toBeLessThan(comfortable - 1);
});

test("the signal runs from the sensor to the valve, and then the radiator heats", () => {
  expect(atShare("brands", 0)).toMatchObject({ signal: 0, heat: 0 });
  expect(atShare("brands", 1)).toMatchObject({ signal: 1, heat: 1 });
});

test("a room that Better Thermostat knows gets exactly as warm as asked", () => {
  expect(atShare("learns", 0).sofa).toBeLessThan(comfortable - 1);
  expect(Math.max(...shown.learns.map(({ sofa }) => sofa))).toBe(comfortable);
});

test("nothing heats while the window is open or the summer is here", () => {
  expect(atShare("airing", 0.8)).toMatchObject({ heat: 0 });
  expect(new Set(shown.summer.map(({ heat }) => heat))).toEqual(new Set([0]));
});

test("at night the valve does not move", () => {
  expect(new Set(shown.night.map(({ open, valve_shows }) => `${open} ${valve_shows}`)).size).toBe(1);
});

test("only the search for faults shows the picture of a thermal camera", () => {
  expect(chapterNames.filter((name) => shown[name].some(({ thermal }) => thermal))).toEqual(["faults"]);
});
