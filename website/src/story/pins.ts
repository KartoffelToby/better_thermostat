import { steering } from "./steering";
import { framesPerShot, tellingFrame, type ChapterName } from "./timeline";
import type { Way } from "./track";

/** A place in the room that a label can point at. `scene/shots.py` knows where they are. */
export type PinPlace = "valve" | "plate" | "sofa" | "sensor" | "hub" | "contact" | "window" | "outside" | "leak" | "radiator" | "table";

const fadeOver = 0.08;
const shownUntil = 0.96;
const shownAfter = 0.2;

interface Pin {
  place: PinPlace;
  value: string;
  /** A number in front of the value that changes with every frame. */
  counts?: readonly number[];
  label: string;
  tone: "hot" | "cold" | "good" | "calm";
  /** The share of the chapter after which the label shows. */
  after?: number;
  /** Hangs the label under its place, where another one stands above. */
  below?: boolean;
}

export const pins: Partial<Record<ChapterName, readonly Pin[]>> = {
  "hot-spot": [{ place: "valve", value: "23 °C", label: "at the radiator", tone: "hot", after: 0.42 }],
  "valve-shuts": [{ place: "plate", value: "Shut", label: "no more hot water", tone: "hot", after: 0.6 }],
  brands: [
    { place: "hub", value: "Better Thermostat", label: "runs on your Home Assistant", tone: "calm", after: 0.03, below: true },
    { place: "sensor", value: "Any sensor", label: "Zigbee, Z-Wave, Matter, Wi-Fi", tone: "cold", after: 0.62 },
    { place: "contact", value: "Window sensor", label: "tells when you air", tone: "cold", after: 0.66 },
    { place: "valve", value: "Most valves", label: "and any mix of them", tone: "good", after: 0.72 },
  ],
  learns: [{ place: "sofa", value: "21 °C", label: "and no warmer", tone: "good", after: 0.6 }],
  steers: [{ place: "plate", value: "\u00a0% open", counts: steering.better.valve, label: "as far as the room needs", tone: "good", after: 0.04 }],
  winter: [{ place: "outside", value: "−2 °C", label: "outside", tone: "cold" }],
  summer: [{ place: "radiator", value: "Off", label: "24 °C outside", tone: "calm" }],
  airing: [
    { place: "contact", value: "Window sensor", label: "sees that you air the room", tone: "calm", after: 0.06 },
    { place: "window", value: "Open", label: "the heating pauses", tone: "cold", after: 0.5, below: true },
  ],
  away: [{ place: "sofa", value: "16 °C", label: "while nobody is there", tone: "calm", after: 0.62 }],
  boost: [{ place: "radiator", value: "Boost", label: "ends by itself", tone: "hot", after: 0.3 }],
  night: [{ place: "valve", value: "Resting", label: "set once, then left alone", tone: "calm", after: 0.12 }],
  faults: [
    { place: "radiator", value: "Heat arrives", label: "all good here", tone: "good", after: 0.12, below: true },
    { place: "leak", value: "Heat escapes", label: "a window that leaks", tone: "cold", after: 0.42 },
  ],
  saves: [
    { place: "window", value: "Airing", label: "pause", tone: "cold", after: 0.12 },
    { place: "sofa", value: "Warm enough", label: "pause", tone: "good", after: 0.3, below: true },
    { place: "table", value: "Nobody home", label: "less heat", tone: "calm", after: 0.48 },
  ],
};

/** How high a label is together with its line, in pixels. story.css draws it larger from 64rem on. */
const roomForLabel = { large: 110, small: 74 };
const largeFrom = 1024;

/** Whether a label hangs under its place: always, or because it stands `above` pixels under the edge of a picture that is `width` wide. */
export function hangsBelow({ below = false }: Pick<Pin, "below">, above: number, width: number): boolean {
  return below || above < (width >= largeFrom ? roomForLabel.large : roomForLabel.small);
}

const smallestStill = 320;

/** The same for a label in a still picture, `share` of its height under the edge. The page is written before anybody knows the screen. */
export function hangsBelowInStill(pin: Pick<Pin, "below">, share: number): boolean {
  return hangsBelow(pin, share * smallestStill, smallestStill);
}

/** How visible a label is when `share` of its chapter has passed, from 0 to 1. */
export function shownWithin({ after = shownAfter }: Pick<Pin, "after">, share: number): number {
  return Math.max(0, Math.min(1, (share - after) / fadeOver, (shownUntil - share) / fadeOver));
}

export const framesPerMove = 4;

/** How the number of a label counts while its clip plays. */
export const countMoves = (counts: readonly number[]): { "--count": number[] } => ({ "--count": counts.filter((_, frame) => frame % framesPerMove === 0) });

/** 16:9, so a picture is this much of its own width high. */
const heightOfWidth = 9 / 16;

/**
 * How a label moves while its clip plays: away from the place where the still
 * picture shows it, in shares of the width of the picture. It appears at its
 * moment and stays, because the clip rests on its last frame. One place in
 * `framesPerMove` frames is enough, the browser finds the way between them.
 */
export function labelMoves({ after = shownAfter }: Pick<Pin, "after">, { x, y }: Way): { translate: string[]; opacity: number[] } {
  const away = (value: number, size: number) => `${Number((value * size * 100).toFixed(2)) || 0}cqw`;
  const frames = Array.from({ length: (framesPerShot - 1) / framesPerMove + 1 }, (_, move) => move * framesPerMove);
  return {
    translate: frames.map((frame) => `${away(x[frame]! - x[tellingFrame]!, 1)} ${away(y[frame]! - y[tellingFrame]!, heightOfWidth)}`),
    opacity: frames.map((frame) => Number(Math.max(0, Math.min(1, (frame / (framesPerShot - 1) - after) / fadeOver)).toFixed(2))),
  };
}
