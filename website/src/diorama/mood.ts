import { displayOf, pictureOf, type Display, type LivingRoom } from "../demo/living-room";
import scene from "./model/scene.json";

/** The lamps whose light `scene/live.py` has calculated one by one. `evening` is what every winter picture has in common. */
export const lampNames = ["lamp", "heat", "sky", "studio", "moon", "sun", "rainbow", "evening"] as const;
export type LampName = (typeof lampNames)[number];

/** What the model shows at one moment. Apart from the lamps every number runs from 0 to 1. Only the heat lamp has to do with the heating, the others light the room. */
export interface Mood {
  /** How strong each lamp is, 1 is the strength it was calculated with. */
  lamps: Record<LampName, number>;
  /** How far the window is open. */
  window: number;
  /** How much cold air comes in through it. */
  draught: number;
  /** How plainly the radiator heats: it glows, the air over it shimmers, and warm air goes through the room. */
  warmAir: number;
  /** How much snow lies in the garden. */
  snow: number;
  snowfall: number;
  /** 0 is a winter evening, 1 a summer day. */
  day: number;
  /** How busily the hub tells the radiator what to do, after it has heard from the room sensor. */
  orders: number;
  /** How busily the sensor on the window tells the hub that it is open. */
  reports: number;
  /** What the display in the room shows. */
  display: Display;
}

type State = (typeof scene.states)["cold"];

const thaw = { begins: 0, ends: 5 };
const windowWideOpen = 70;
const calmStream = 0.6;

/** Seconds until about two thirds of a change have happened. */
const pace = { lamps: 0.3, window: 0.35, air: 0.7, snow: 0.6 };
const closeEnough = 0.0005;

const share = (value: number): number => Math.min(1, Math.max(0, value));
const between = (from: number, to: number, part: number): number => from + (to - from) * part;

function lampsOf({ lamp, heat, sky, studio, moon, sun, rainbow, summer }: State): Mood["lamps"] {
  return { lamp, heat, sky, studio, moon, sun, rainbow, evening: summer ? 0 : 1 };
}

const mapLamps = (value: (name: LampName) => number): Mood["lamps"] =>
  Object.fromEntries(lampNames.map((name) => [name, value(name)])) as Mood["lamps"];

/** What the model looks like while the room is as it is. The numbers are the ones the pictures of `scene/shots.py` have. */
export function moodOf(room: LivingRoom): Mood {
  const { shows, heats } = pictureOf(room);
  const { cold, warm, ...special } = scene.states;
  return {
    lamps: lampsOf(shows ? special[shows] : heats ? warm : cold),
    window: room.windowOpen ? special.airing.wing / windowWideOpen : 0,
    draught: room.windowOpen && shows === "airing" ? 1 : 0,
    warmAir: heats ? (shows === "boost" ? 1 : calmStream) : 0,
    snow: share((thaw.ends - room.outdoor) / (thaw.ends - thaw.begins)),
    snowfall: room.outdoor <= thaw.begins ? 1 : 0,
    day: shows === "summer" ? 1 : 0,
    orders: heats ? 1 : 0,
    reports: room.windowOpen ? 1 : 0,
    display: displayOf(room),
  };
}

const plainToSee = 0.05;

/** Whether somebody would notice the way from one mood to the other. A room that slowly gets warmer is no such change. */
export function differs(one: Mood, other: Mood): boolean {
  const { lamps, display, ...rest } = one;
  if (display !== other.display) return true;
  const names = Object.keys(rest) as (keyof typeof rest)[];
  const ways = [...lampNames.map((name) => lamps[name] - other.lamps[name]), ...names.map((name) => rest[name] - other[name])];
  return ways.some((way) => Math.abs(way) > plainToSee);
}

/** Comes closer to another number, fast at first, and arrives there. */
function closer(from: number, to: number, seconds: number, slowness: number): number {
  const next = between(to, from, Math.exp(-seconds / slowness));
  return Math.abs(next - to) < closeEnough ? to : next;
}

/** The mood a moment later, on the way to another one. */
export function towards(mood: Mood, target: Mood, seconds: number): Mood {
  const step = (name: Exclude<keyof Mood, "lamps" | "display">, slowness: number) => closer(mood[name], target[name], seconds, slowness);
  return {
    lamps: mapLamps((name) => closer(mood.lamps[name], target.lamps[name], seconds, pace.lamps)),
    window: step("window", pace.window),
    draught: step("draught", pace.air),
    warmAir: step("warmAir", pace.air),
    snow: step("snow", pace.snow),
    snowfall: step("snowfall", pace.air),
    day: step("day", pace.lamps),
    orders: step("orders", pace.air),
    reports: step("reports", pace.lamps),
    display: target.display,
  };
}
