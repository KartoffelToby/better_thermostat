import { expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, type Element, type Node } from "../checks/page";
import { inSquare, square } from "../src/story/framing";
import { framesPerMove, labelMoves, pins } from "../src/story/pins";
import { chapterNames, clipFrames, clipSeconds, framesPerShot, tellingFrame } from "../src/story/timeline";
import { track, wayOf } from "../src/story/track";
import { finishedSite } from "./site";

const told = chapterNames.filter((name) => name !== "start");
const clipOf = (name: string) => Bun.file(join(import.meta.dir, `../src/story/clips/${name}.mp4`));
const allPins = told.flatMap((chapter) => (pins[chapter] ?? []).map((pin) => ({ chapter, ...pin })));
const mostBytes = 1_200_000;
const moves = (framesPerShot - 1) / framesPerMove + 1;
const telling = tellingFrame / framesPerMove;

/** The parts an MP4 file consists of, in their order: a name of four letters behind a size of four bytes. */
function partsOf(file: DataView): string[] {
  const parts: string[] = [];
  for (let at = 0; at < file.byteLength; at += file.getUint32(at)) {
    parts.push(String.fromCharCode(...[4, 5, 6, 7].map((place) => file.getUint8(at + place))));
  }
  return parts;
}

/** The width and height a video track says it has: the last eight bytes of its head, in steps of 1/65536 pixel. */
function sizeIn(file: DataView): [number, number] {
  const head = Buffer.from(file.buffer).indexOf("tkhd") - 4;
  const end = head + file.getUint32(head);
  return [file.getUint32(end - 8) / 65536, file.getUint32(end - 4) / 65536];
}

function elements(nodes: Node[], matches: (element: Element) => boolean): Element[] {
  return nodes.flatMap((node) => [...(isElement(node) && matches(node) ? [node] : []), ...elements(childrenOf(node), matches)]);
}

test("every chapter below the opening has a square clip that is small and can start before it has arrived", async () => {
  for (const name of told) {
    const bytes = await clipOf(name).bytes();
    const file = new DataView(new Uint8Array(bytes).buffer);
    const parts = partsOf(file);
    expect(parts.indexOf("moov")).toBeGreaterThan(0);
    expect(parts.indexOf("moov")).toBeLessThan(parts.indexOf("mdat"));
    expect(sizeIn(file)).toEqual([square.width, square.height]);
    expect(bytes.length).toBeLessThan(mostBytes);
  }
});

test("a clip ends before a visitor would need a button to stop it", () => {
  expect(clipFrames).toBe((framesPerShot - 1) * 2 + 1);
  expect(clipSeconds).toBeGreaterThan(3);
  expect(clipSeconds).toBeLessThan(5);
});

test("the page names the clip of each chapter and loads none of them by itself", () => {
  const site = finishedSite();
  const home = parse(site.read("/")).childNodes;
  const clips = elements(home, ({ tagName }) => tagName === "bt-clip").map((clip) => attribute(clip, "data-clip")!);
  expect(clips).toHaveLength(told.length);
  for (const clip of clips) expect(existsSync(join(site.directory, clip))).toBe(true);
  expect(elements(home, ({ tagName }) => tagName === "video" || tagName === "source")).toEqual([]);
});

test("a label stands still where the still picture shows it, and moves with the clip around that place", () => {
  for (const { chapter, ...pin } of allPins) {
    const { translate, opacity } = labelMoves(pin, wayOf(chapter, pin.place));
    expect(translate).toHaveLength(moves);
    expect(translate[telling]).toBe("0cqw 0cqw");
    expect(opacity[telling]).toBe(1);
  }
});

test("a label comes with its moment in the clip and stays to the end", () => {
  const { opacity } = labelMoves({ after: 0.5 }, { x: Array(framesPerShot).fill(0.5), y: Array(framesPerShot).fill(0.5) });
  expect(opacity.slice(0, 14)).toEqual(Array(14).fill(0));
  expect(opacity.slice(-10)).toEqual(Array(10).fill(1));
});

test("a label points into the clip as long as it is visible", () => {
  const outside = allPins.flatMap(({ chapter, ...pin }) => {
    const { focus } = track[chapter];
    const way = wayOf(chapter, pin.place);
    const { opacity } = labelMoves(pin, way);
    return opacity.flatMap((visible, move) => {
      const frame = move * framesPerMove;
      const [x, y] = inSquare([way.x[frame]!, way.y[frame]!], focus);
      return visible && Math.min(x, y, 1 - x, 1 - y) < 0 ? [`${chapter}: ${pin.value.en} in frame ${frame}`] : [];
    });
  });
  expect(outside).toEqual([]);
});
