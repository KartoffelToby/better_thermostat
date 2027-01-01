/**
 * Which frame of the film stands behind which line of the text.
 *
 * The film has one shot for each chapter of the home page. Progress counts the
 * chapters that have passed the reading line: 2.5 is the middle of the third.
 */
export const chapterNames = [
  "start",
  "hot-spot",
  "valve-shuts",
  "brands",
  "learns",
  "steers",
  "winter",
  "summer",
  "airing",
  "away",
  "boost",
  "night",
  "faults",
  "saves",
  "free",
] as const;

export type ChapterName = (typeof chapterNames)[number];

/** How many frames `scene/film.py` renders for each shot. */
export const framesPerShot = 109;

/** How many frames of a clip follow each frame of the film. The one in between is calculated. */
export const clipSteps = 2;
export const clipFrames = (framesPerShot - 1) * clipSteps + 1;
export const clipFramesPerSecond = 60;
export const clipSeconds = clipFrames / clipFramesPerSecond;

/** The frame that stands for a whole chapter as its still picture: late enough that all its labels show. */
export const tellingFrame = 88;

const lastFrame = framesPerShot - 1;
const lastChapter = chapterNames.length - 1;

/** The share of a chapter over which one shot dissolves into the next, on each side of the cut. */
const dissolve = 0.06;

/** The first chapter fills the window before anyone scrolls, so its shot starts with the reading line in its middle. */
export const readingLine = 0.55;

const framesToTakeOver = 20;

interface Layer {
  shot: number;
  /** The frame, with a fraction between two of them. */
  frame: number;
  opacity: number;
}

const within = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value));

function chapterAt(progress: number): { chapter: number; share: number } {
  const chapter = within(Math.floor(progress), 0, lastChapter);
  return { chapter, share: within(progress - chapter, 0, 1) };
}

function shareOfShot(chapter: number, share: number): number {
  return chapter === 0 ? within((share - readingLine) / (1 - readingLine), 0, 1) : share;
}

/** The pictures to draw on top of each other, the lowest first. */
export function layersAt(progress: number): Layer[] {
  const { chapter, share } = chapterAt(progress);
  const layer: Layer = { shot: chapter, frame: shareOfShot(chapter, share) * lastFrame, opacity: 1 };
  if (chapter > 0 && share < dissolve) {
    const before: Layer = { shot: chapter - 1, frame: lastFrame, opacity: 1 };
    return [before, { ...layer, opacity: 0.5 + share / dissolve / 2 }];
  }
  if (chapter < lastChapter && share > 1 - dissolve) {
    const after: Layer = { shot: chapter + 1, frame: 0, opacity: (share - 1 + dissolve) / dissolve / 2 };
    return [layer, after];
  }
  return [layer];
}

/** The frames to have ready: what is drawn now, and the start or the end of the shot that comes next. */
export function readyAt(progress: number): Pick<Layer, "shot" | "frame">[] {
  const { chapter, share } = chapterAt(progress);
  const soon = 0.35;
  return [
    { shot: chapter, frame: shareOfShot(chapter, share) * lastFrame },
    ...(share > 1 - soon && chapter < lastChapter ? [{ shot: chapter + 1, frame: 0 }] : []),
    ...(share < soon && chapter > 0 ? [{ shot: chapter - 1, frame: lastFrame }] : []),
  ];
}

/** How far the film covers the model that the visitor plays with. It takes over as soon as somebody scrolls. */
export function filmOver(progress: number): number {
  const { chapter, share } = chapterAt(progress);
  return chapter === 0 ? within((shareOfShot(chapter, share) * lastFrame) / framesToTakeOver, 0, 1) : 1;
}

/** The progress at which the picture comes to rest: one whole frame, never a mixture of two. */
export function restAt(progress: number): number {
  const { chapter, share } = chapterAt(progress);
  const rest = Math.round(shareOfShot(chapter, share) * lastFrame) / lastFrame;
  return chapter + (chapter === 0 ? readingLine + rest * (1 - readingLine) : rest);
}

/** What a list with one value for each frame says between two of them. */
export function valueAt(values: readonly number[], frame: number): number {
  const before = Math.floor(frame);
  const from = values[before]!;
  return from + ((values[before + 1] ?? from) - from) * (frame - before);
}
