import type { Words } from "../language/languages";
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
  value: Words;
  /** A number in front of the value that changes with every frame. */
  counts?: readonly number[];
  label: Words;
  tone: "hot" | "cold" | "good" | "calm";
  /** The share of the chapter after which the label shows. */
  after?: number;
  /** Hangs the label under its place, where another one stands above. */
  below?: boolean;
}

export const pins: Partial<Record<ChapterName, readonly Pin[]>> = {
  "hot-spot": [{ place: "valve", value: { en: "23 °C", de: "23 °C" }, label: { en: "at the radiator", de: "am Heizkörper" }, tone: "hot", after: 0.42 }],
  "valve-shuts": [{ place: "plate", value: { en: "Shut", de: "Zu" }, label: { en: "no more hot water", de: "kein heißes Wasser mehr" }, tone: "hot", after: 0.6 }],
  brands: [
    { place: "hub", value: { en: "Better Thermostat", de: "Better Thermostat" }, label: { en: "runs on your Home Assistant", de: "läuft auf deinem Home Assistant" }, tone: "calm", after: 0.03, below: true },
    { place: "sensor", value: { en: "Any sensor", de: "Dein Sensor" }, label: { en: "Zigbee, Z-Wave, Matter, Wi-Fi", de: "Zigbee, Z-Wave, Matter, WLAN" }, tone: "cold", after: 0.62 },
    { place: "contact", value: { en: "Window sensor", de: "Fenstersensor" }, label: { en: "tells when you air", de: "meldet, wenn du lüftest" }, tone: "cold", after: 0.66 },
    { place: "valve", value: { en: "Most valves", de: "Dein Ventil" }, label: { en: "and any mix of them", de: "fast jede Marke" }, tone: "good", after: 0.72 },
  ],
  learns: [{ place: "sofa", value: { en: "21 °C", de: "21 °C" }, label: { en: "and no warmer", de: "und nicht wärmer" }, tone: "good", after: 0.6 }],
  steers: [{ place: "plate", value: { en: "\u00a0% open", de: "\u00a0% offen" }, counts: steering.better.valve, label: { en: "as far as the room needs", de: "so weit, wie der Raum es braucht" }, tone: "good", after: 0.04 }],
  winter: [{ place: "outside", value: { en: "−2 °C", de: "−2 °C" }, label: { en: "outside", de: "draußen" }, tone: "cold" }],
  summer: [{ place: "radiator", value: { en: "Off", de: "Aus" }, label: { en: "24 °C outside", de: "24 °C draußen" }, tone: "calm" }],
  airing: [
    { place: "contact", value: { en: "Window sensor", de: "Fenstersensor" }, label: { en: "sees that you air the room", de: "merkt, dass du lüftest" }, tone: "calm", after: 0.06 },
    { place: "window", value: { en: "Open", de: "Offen" }, label: { en: "the heating pauses", de: "die Heizung pausiert" }, tone: "cold", after: 0.5, below: true },
  ],
  away: [{ place: "sofa", value: { en: "16 °C", de: "16 °C" }, label: { en: "while nobody is there", de: "solange niemand da ist" }, tone: "calm", after: 0.62 }],
  boost: [{ place: "radiator", value: { en: "Boost", de: "Boost" }, label: { en: "ends by itself", de: "endet von selbst" }, tone: "hot", after: 0.3 }],
  night: [{ place: "valve", value: { en: "Resting", de: "Ruht" }, label: { en: "set once, then left alone", de: "einmal gestellt, dann Ruhe" }, tone: "calm", after: 0.12 }],
  faults: [
    { place: "radiator", value: { en: "Heat arrives", de: "Wärme kommt an" }, label: { en: "all good here", de: "hier ist alles gut" }, tone: "good", after: 0.12, below: true },
    { place: "leak", value: { en: "Heat escapes", de: "Wärme entweicht" }, label: { en: "a window that leaks", de: "ein undichtes Fenster" }, tone: "cold", after: 0.42 },
  ],
  saves: [
    { place: "window", value: { en: "Airing", de: "Lüften" }, label: { en: "pause", de: "Pause" }, tone: "cold", after: 0.12 },
    { place: "sofa", value: { en: "Warm enough", de: "Warm genug" }, label: { en: "pause", de: "Pause" }, tone: "good", after: 0.3, below: true },
    { place: "table", value: { en: "Nobody home", de: "Niemand da" }, label: { en: "less heat", de: "weniger Wärme" }, tone: "calm", after: 0.48 },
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
