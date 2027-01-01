/** Where a chapter's text stands: the way from the top of the window and its height, in pixels. */
interface Stretch {
  top: number;
  height: number;
}

/**
 * How many chapters have passed the reading line, as a number between 0 and
 * the number of chapters. 1.5 means the line runs through the middle of the second.
 */
export function progressOf(chapters: readonly Stretch[], line: number): number {
  const passed = chapters.map(({ top, height }) => Math.min(1, Math.max(0, (line - top) / height)));
  return passed.reduce((sum, share) => sum + share, 0);
}

const catchUpPerSecond = 7;
const closeEnough = 1e-4;

/** The next value of a number that runs after `target` and comes to rest there. */
export function follow(value: number, target: number, seconds: number): number {
  const next = target + (value - target) * Math.exp(-catchUpPerSecond * seconds);
  return Math.abs(target - next) < closeEnough ? target : next;
}
