/** A place in a picture, as shares of its width and height from the left top corner. */
type Place = readonly [x: number, y: number];

export interface Size {
  width: number;
  height: number;
}

/** The text stands beside the picture. story.css asks the same question. */
export const wideLayout = "(min-width: 64rem) and (min-aspect-ratio: 5/4)";

/**
 * The screens on which scrolling winds the film on. A thumb scrolls in long
 * swipes, and a phone cannot unpack single pictures that fast. There every
 * chapter has a clip instead, see `clips.ts`.
 */
export const filmLayout = `${wideLayout} and (not (pointer: coarse))`;

/** The pictures of the film. */
export const frame = { width: 1920, height: 1080 } as const;

/** The pictures of a clip: a square cut out of a picture of the film. */
export const square = { width: 1080, height: 1080 } as const;

const squareWidth = frame.height / frame.width;

/** Where the square starts in the wide picture, so that `focus` stands in its middle. Both are shares of the width. */
export function squareFrom(focus: number): number {
  return Math.min(1 - squareWidth, Math.max(0, focus - squareWidth / 2));
}

/** Turns a place in the wide picture into one in the square around `focus`. */
export function inSquare([x, y]: Place, focus: number): Place {
  return [(x - squareFrom(focus)) / squareWidth, y];
}

/** Which part stays in sight when the picture is wider than its box. story.css says the same to the canvas. */
const keptInSight = 0.9;

/** Where the whole picture lies when it covers a box, in pixels from the left top corner of the box. */
export function pictureIn(box: Size): Size & { left: number; top: number } {
  const zoom = Math.max(box.width / frame.width, box.height / frame.height);
  const [width, height] = [frame.width * zoom, frame.height * zoom];
  return { width, height, left: (box.width - width) * keptInSight, top: (box.height - height) / 2 };
}

/** Where a place of the film is seen in a box that the film covers, in pixels. */
export function inBox([x, y]: Place, box: Size): Place {
  const { width, height, left, top } = pictureIn(box);
  return [x * width + left, y * height + top];
}
