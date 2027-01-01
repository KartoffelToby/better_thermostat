import { expect, test } from "bun:test";
import { languageCodes, type Language } from "../src/language/languages";
import { inBox, inSquare } from "../src/story/framing";
import { framesPerMove, hangsBelow, hangsBelowInStill, labelMoves, pins } from "../src/story/pins";
import { chapterNames, framesPerShot, tellingFrame } from "../src/story/timeline";
import { track, wayOf, type Way } from "../src/story/track";

interface Screen {
  width: number;
  height: number;
  still?: boolean;
}

interface Box {
  name: string;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const screens: Record<string, Screen> = {
  desktop: { width: 1440, height: 844 },
  laptop: { width: 1280, height: 664 },
  "still picture on a desktop": { width: 690, height: 690, still: true },
  "still picture on a tablet": { width: 430, height: 430, still: true },
  "still picture on a phone": { width: 390, height: 390, still: true },
  "still picture on a small phone": { width: 320, height: 320, still: true },
  "still picture on a phone on its side": { width: 300, height: 300, still: true },
};

/** The sizes in story.css, in pixels. A letter is a bit more than half as wide as it is high. */
const letter = 0.54;
const large = { value: 22.4, label: 13.4, line: 45.6, sides: 27, edges: 18.4 };
const onPicture = (width: number) => ({ value: Math.min(17.6, 0.0452 * width), label: Math.min(12.2, 0.0338 * width), line: 24.8, sides: 19, edges: 11.6 });

/** The labels that show in a frame. Over a still picture they lean and hang as the telling frame says, also while its clip moves them. */
function labelsOn(language: Language, chapter: (typeof chapterNames)[number], { width, height, still }: Screen, frame = tellingFrame): Box[] {
  const { focus } = track[chapter];
  const list = (pins[chapter] ?? []).filter((pin) => labelMoves(pin, wayOf(chapter, pin.place)).opacity[frame / framesPerMove]! > 0);
  const placeOf = ({ x, y }: Way, at: number) => [x[at]!, y[at]!] as const;
  return list.map((pin) => {
    const size = still ? onPicture(width) : large;
    const way = wayOf(chapter, pin.place);
    const [inPictureX, inPictureY] = inSquare(placeOf(way, frame), focus);
    const [x, y] = still ? [inPictureX * width, inPictureY * height] : inBox(placeOf(way, frame), { width, height });
    const label = still && pins[chapter]!.length > 1 ? "" : pin.label[language];
    const value = pin.counts ? `100${pin.value[language]}` : pin.value[language];
    const wide = Math.max(value.length * size.value, label.length * size.label) * letter + size.sides;
    const high = size.value * 1.15 + (label ? size.label * 1.3 + 1.6 : 0) + size.edges;
    const lean = still ? inSquare(placeOf(way, tellingFrame), focus)[0] : x / width;
    const left = x - lean * wide;
    const below = still ? hangsBelowInStill(pin, way.y[tellingFrame]!) : hangsBelow(pin, y, width);
    const top = below ? y + size.line : y - size.line - high;
    return { name: pin.value[language], left, right: left + wide, top, bottom: top + high };
  });
}

const covers = (one: Box, other: Box): boolean =>
  one.left < other.right && other.left < one.right && one.top < other.bottom && other.top < one.bottom;

function problemsWith(boxes: Box[], { width, height }: Screen): string[] {
  return boxes.flatMap((box, index) => [
    ...boxes.slice(index + 1).filter((other) => covers(box, other)).map((other) => `"${box.name}" covers "${other.name}"`),
    ...(box.top < 0 || box.bottom > height || box.left < 0 || box.right > width ? [`"${box.name}" is cut off`] : []),
  ]);
}

const wrongIn = (frame: number, sizes: [string, Screen][]): string[] =>
  sizes.flatMap(([screen, size]) =>
    languageCodes.flatMap((language) =>
      chapterNames.flatMap((chapter) => problemsWith(labelsOn(language, chapter, size, frame), size).map((problem) => `${screen}, ${language}, ${chapter}, frame ${frame}: ${problem}`)),
    ),
  );

test("no label covers another one or is cut off, on any screen", () => {
  expect(wrongIn(tellingFrame, Object.entries(screens))).toEqual([]);
});

test("the chapter about the devices names every one that takes part", () => {
  expect(pins.brands!.map(({ place }) => place).sort()).toEqual(["contact", "hub", "sensor", "valve"]);
});

test("the labels stay apart and complete while a clip moves them", () => {
  const stills = Object.entries(screens).filter(([, { still }]) => still);
  const frames = Array.from({ length: (framesPerShot - 1) / framesPerMove + 1 }, (_, move) => move * framesPerMove);
  expect(frames.flatMap((frame) => wrongIn(frame, stills))).toEqual([]);
});

test("a label hangs under its place when the edge of the picture leaves no room above", () => {
  expect(hangsBelow({}, 300, 1440)).toBe(false);
  expect(hangsBelow({}, 60, 1440)).toBe(true);
  expect(hangsBelowInStill({}, 0.4)).toBe(false);
  expect(hangsBelowInStill({}, 0.1)).toBe(true);
  expect(hangsBelow({ below: true }, 300, 1440)).toBe(true);
});
