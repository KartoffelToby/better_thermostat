/**
 * The room behind the demo card: a simple model of a living room that Better
 * Thermostat heats. Every function returns the room as it is afterwards.
 *
 * It follows the rules of the integration for presets, boost, open windows and
 * the outdoor threshold. How fast the room warms and cools is made up.
 */

/** The temperatures Better Thermostat ships, in °C. docs/setup/presets.md lists them. */
export const presetTargets = { away: 16, sleep: 18, eco: 19, home: 20, comfort: 21, activity: 22, boost: 24 } as const;

export type Preset = keyof typeof presetTargets;
export const presetNames = Object.keys(presetTargets) as Preset[];

interface Setting {
  preset: Preset | "none";
  target: number;
}

export interface LivingRoom extends Setting {
  mode: "heat" | "off";
  action: "heating" | "idle" | "off";
  /** How warm it is on the sofa. */
  room: number;
  outdoor: number;
  windowOpen: boolean;
  /** False while it is so warm outside that the heating stays off. */
  callForHeat: boolean;
  /** The target from before the first preset. */
  ownTarget: number;
  /** What a boost gives back, and how long it has lasted. */
  boost: { minutes: number; before: Setting } | undefined;
}

const outdoorThreshold = 20;
const tolerance = 0.3;
const boostMinutes = 120;

/** Degrees per minute at a fully open valve. */
const heatingRate = 0.085;
const boostHeatsMore = 1.7;
/** How far the valve stays open at least. Over the last degree it closes bit by bit down to this. */
const smallestOpening = 0.32;
/** The share of the difference to the outdoor temperature that a room loses per minute. */
const loss = 0.00055;
const lossThroughWindow = 0.007;

export const evening: LivingRoom = {
  mode: "heat",
  action: "heating",
  preset: "none",
  target: 21,
  ownTarget: 21,
  room: 19,
  outdoor: -2,
  windowOpen: false,
  callForHeat: true,
  boost: undefined,
};

export function setTarget(room: LivingRoom, target: number): LivingRoom {
  return decided({ ...room, preset: "none", target, ownTarget: target, boost: undefined });
}

export function setPreset(room: LivingRoom, preset: Preset | "none"): LivingRoom {
  if (preset === "none") return decided({ ...room, preset, target: room.ownTarget, boost: undefined });
  const before: Setting = room.boost?.before ?? { preset: room.preset, target: room.target };
  const boost = preset === "boost" ? { minutes: 0, before } : undefined;
  return decided({ ...room, preset, target: presetTargets[preset], boost });
}

export function setMode(room: LivingRoom, mode: LivingRoom["mode"]): LivingRoom {
  return decided({ ...room, mode });
}

export function openWindow(room: LivingRoom, windowOpen: boolean): LivingRoom {
  return decided({ ...room, windowOpen });
}

export function setOutdoor(room: LivingRoom, outdoor: number): LivingRoom {
  return decided({ ...room, outdoor, callForHeat: outdoor < outdoorThreshold });
}

/** What Better Thermostat does now. It starts below the tolerance and goes on until the target. */
function decided(room: LivingRoom): LivingRoom {
  if (room.mode === "off") return { ...room, action: "off" };
  const enough = room.action === "heating" ? room.target : room.target - tolerance;
  const heats = room.callForHeat && !room.windowOpen && room.room < enough;
  return { ...room, action: heats ? "heating" : "idle" };
}

export function after(room: LivingRoom, minutes: number): LivingRoom {
  const opening = Math.min(1, Math.max(smallestOpening, room.target - room.room));
  const heat = room.action === "heating" ? heatingRate * opening * (room.preset === "boost" ? boostHeatsMore : 1) : 0;
  const lost = (room.room - room.outdoor) * (room.windowOpen ? lossThroughWindow : loss);
  const warmer = room.room + (heat - lost) * minutes;
  const stopsAt = room.action === "heating" ? Math.max(room.room, room.target) : Infinity;
  return decided(boosted({ ...room, room: Math.min(warmer, stopsAt) }, minutes));
}

function boosted(room: LivingRoom, minutes: number): LivingRoom {
  if (!room.boost) return room;
  const passed = room.boost.minutes + minutes;
  if (passed < boostMinutes && room.room < room.target) return { ...room, boost: { ...room.boost, minutes: passed } };
  return { ...room, ...room.boost.before, boost: undefined };
}

/** The pictures of the model, as `scene/shots.py` names them. */
export type ModelPicture = "cold" | "warm" | "boost" | "away" | "sleep" | "airing" | "summer";

interface Picture {
  /** Covers the usual evening while something special happens. */
  shows: Exclude<ModelPicture, "cold" | "warm"> | undefined;
  /** Whether the radiator heats, which the warm picture shows. */
  heats: boolean;
}

export const pictureOf = (room: LivingRoom): Picture => ({ shows: somethingSpecial(room), heats: room.action === "heating" });

/** What the display in the room can show: the card in each of these situations. */
export const displays = ["heating", "idle", "off", "boost", "away", "sleep", "airing", "summer"] as const;
export type Display = (typeof displays)[number];

/** Which picture the display in the room shows, so that it says the same as the card the visitor turns. */
export function displayOf(room: LivingRoom): Display {
  if (room.mode === "off") return "off";
  return somethingSpecial(room) ?? (room.action === "heating" ? "heating" : "idle");
}

/** How strongly one of the pictures shows. The evening without heat lies under all others. */
export function opacityOf(picture: ModelPicture, room: LivingRoom): number {
  const { shows, heats } = pictureOf(room);
  if (picture === "warm") return heats ? 1 : 0;
  return picture === "cold" || picture === shows ? 1 : 0;
}

function somethingSpecial({ callForHeat, windowOpen, preset, action }: LivingRoom): Picture["shows"] {
  if (!callForHeat) return "summer";
  if (windowOpen) return "airing";
  if (preset === "away" || preset === "sleep") return preset;
  return preset === "boost" && action === "heating" ? "boost" : undefined;
}
