/**
 * The turntable under the model. The visitor takes hold of it and turns it. It
 * keeps turning for a moment when they let go. Until somebody touches it, it
 * sways a little, which shows that the room is more than a picture.
 */

/** How far the camera has moved from where the picture was taken, in radians. */
export interface Angle {
  around: number;
  above: number;
}

export interface Turn extends Angle {
  /** How fast it turns by itself, in radians per second. */
  spin: number;
  /** What the hand has added since the last moment. */
  pull: number;
  held: boolean;
  /** Goes back to where the picture was taken, because the film begins there. */
  home: boolean;
  /** How far it sways, and since when. */
  sway: number;
  swaying: number;
  touched: boolean;
}

/** A hand that crosses the whole model turns it half around. */
const radiansAcross = Math.PI;
const steepness = { lowest: -0.27, highest: 0.62 };
const widestSway = 0.075;
const secondsOfASway = 11;
const secondsToStartSwaying = 5;
const friction = 2.6;
const swiftness = 9;
const slowestSpin = 0.004;
const closeToHome = 0.01;
/** How much of the last speed a hand keeps in each moment, so that one uneven step does not count. */
const memory = 0.6;

export const standing: Turn = { around: 0, above: 0, spin: 0, pull: 0, held: false, home: false, sway: 0, swaying: 0, touched: false };

const swayOf = ({ sway, swaying }: Turn): number => sway * Math.sin((2 * Math.PI * swaying) / secondsOfASway);

export const angleOf = (turn: Turn): Angle => ({ around: turn.around + swayOf(turn), above: turn.above });

export const grabbed = (turn: Turn): Turn => ({
  ...turn,
  around: turn.around + swayOf(turn),
  sway: 0,
  spin: 0,
  pull: 0,
  held: true,
  touched: true,
});

/** Moves the table with the hand. Both ways are shares of the width of the picture. */
export function dragged(turn: Turn, way: { x: number; y: number }): Turn {
  const around = -way.x * radiansAcross;
  const above = Math.min(steepness.highest, Math.max(steepness.lowest, turn.above + way.y * radiansAcross));
  return { ...turn, around: turn.around + around, above, pull: turn.pull + around };
}

export const released = (turn: Turn): Turn => ({ ...turn, held: false });

export const sentHome = (turn: Turn, home: boolean): Turn => ({ ...turn, home });

const shortWay = (angle: number): number => Math.atan2(Math.sin(angle), Math.cos(angle));

/** Whether the table is so close to where the picture was taken that nobody sees the difference. */
export const isHome = (turn: Turn): boolean => turn.home && Math.hypot(turn.around + swayOf(turn), turn.above) < closeToHome;

/** The table without any movement of its own, for a visitor who asked for less motion. */
export const still = (turn: Turn): Turn => ({ ...turn, spin: 0, pull: 0, sway: 0, touched: true, ...(turn.home && { around: 0, above: 0 }) });

/** The table a moment later. */
export function turnAfter(turn: Turn, seconds: number): Turn {
  if (turn.home) return goingHome(turn, seconds);
  if (turn.held) return { ...turn, pull: 0, spin: turn.spin * memory + (turn.pull / seconds) * (1 - memory) };
  if (!turn.touched) {
    const sway = Math.min(widestSway, turn.sway + (widestSway / secondsToStartSwaying) * seconds);
    return { ...turn, sway, swaying: turn.swaying + seconds };
  }
  const spin = turn.spin * Math.exp(-friction * seconds);
  return { ...turn, around: turn.around + turn.spin * seconds, spin: Math.abs(spin) < slowestSpin ? 0 : spin };
}

function goingHome(turn: Turn, seconds: number): Turn {
  const left = Math.exp(-swiftness * seconds);
  const angle = shortWay(turn.around + swayOf(turn)) * left;
  const above = turn.above * left;
  const there = Math.hypot(angle, above) < slowestSpin / 10;
  return { ...turn, around: there ? 0 : angle, above: there ? 0 : above, spin: 0, pull: 0, sway: 0, swaying: 0 };
}
