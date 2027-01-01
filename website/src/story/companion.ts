import { evening, presetTargets, type LivingRoom, type Preset } from "../demo/living-room";
import type { ChapterName } from "./timeline";

const inPreset = (preset: Preset): Partial<LivingRoom> => ({ preset, target: presetTargets[preset] });

/**
 * What the small card beside the film shows in each chapter. How warm the room
 * is comes from the film itself. The first chapters have no card, because
 * Better Thermostat only takes over after them.
 */
const chapters: Partial<Record<ChapterName, (warmth: number) => Partial<LivingRoom>>> = {
  brands: () => ({ action: "heating" }),
  learns: (warmth) => ({ action: warmth < evening.target ? "heating" : "idle" }),
  steers: () => ({ action: "heating" }),
  winter: () => ({ action: "heating" }),
  summer: () => ({ action: "idle", outdoor: 24, callForHeat: false }),
  airing: (warmth) => ({ action: "idle", windowOpen: warmth < evening.target }),
  away: (warmth) => ({ ...(warmth < evening.target && inPreset("away")), action: "idle" }),
  boost: (warmth) => ({ ...inPreset("boost"), action: warmth < presetTargets.boost ? "heating" : "idle" }),
  night: () => ({ ...inPreset("sleep"), action: "idle" }),
  faults: () => ({ action: "heating" }),
  saves: () => ({ action: "idle" }),
};

/** The room as the card shows it, or nothing in a chapter without a card. */
export function companionOf(chapter: ChapterName, warmth: number): LivingRoom | undefined {
  const shown = chapters[chapter];
  return shown && { ...evening, room: warmth, ...shown(warmth) };
}
