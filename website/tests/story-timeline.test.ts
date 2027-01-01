import { expect, test } from "bun:test";
import { chapterNames, filmOver, framesPerShot, layersAt, readingLine, readyAt, restAt, valueAt } from "../src/story/timeline";

const last = framesPerShot - 1;
const steps = Array.from({ length: chapterNames.length * 200 + 1 }, (_, index) => index / 200);

/** How much of the screen each frame covers, with the frames of all shots counted through. */
function mixAt(progress: number): Map<number, number> {
  const mix = new Map<number, number>();
  for (const { shot, frame, opacity } of layersAt(progress)) {
    for (const [place, share] of mix) mix.set(place, share * (1 - opacity));
    mix.set(shot * framesPerShot + frame, opacity);
  }
  return mix;
}

test("the first shot starts with its first frame before anyone scrolls", () => {
  expect(layersAt(readingLine)).toEqual([{ shot: 0, frame: 0, opacity: 1 }]);
  expect(layersAt(0)).toEqual([{ shot: 0, frame: 0, opacity: 1 }]);
});

test("the model to play with is in sight until somebody scrolls, then the film takes over", () => {
  expect(filmOver(readingLine)).toBe(0);
  expect(filmOver(readingLine + 0.02)).toBeGreaterThan(0);
  expect(filmOver(0.75)).toBe(1);
  expect(steps.filter((progress) => progress >= 1).every((progress) => filmOver(progress) === 1)).toBe(true);
});

test("the film stops at its last frame", () => {
  const end = [{ shot: chapterNames.length - 1, frame: last, opacity: 1 }];
  expect(layersAt(chapterNames.length)).toEqual(end);
  expect(layersAt(chapterNames.length + 3)).toEqual(end);
});

test("one shot dissolves into the next without a jump", () => {
  for (let cut = 1; cut < chapterNames.length; cut++) {
    const [before, after] = [mixAt(cut - 1e-9), mixAt(cut)];
    const next = cut * framesPerShot;
    expect(after.get(next)).toBeCloseTo(0.5);
    expect(before.get(next)).toBeCloseTo(0.5);
  }
});

test("everything that is drawn is made ready, and the next shot before its turn", () => {
  for (const progress of steps) {
    const ready = readyAt(progress);
    for (const { shot, frame } of layersAt(progress)) expect(ready.some((wanted) => wanted.shot === shot && Math.abs(wanted.frame - frame) < framesPerShot * 0.1)).toBe(true);
    expect(ready.length).toBeLessThanOrEqual(2);
  }
  expect(readyAt(2.8)).toContainEqual({ shot: 3, frame: 0 });
  expect(readyAt(3.2)).toContainEqual({ shot: 2, frame: last });
});

test("the lowest picture always covers the stage", () => {
  for (const progress of steps) expect(layersAt(progress)[0]!.opacity).toBe(1);
});

test("the picture rests on a whole frame, close to the line that is read", () => {
  for (const progress of steps) {
    const rest = restAt(progress);
    for (const { frame } of layersAt(rest)) expect(Math.abs(frame - Math.round(frame))).toBeLessThan(1e-6);
    if (progress >= readingLine) expect(Math.abs(rest - progress)).toBeLessThanOrEqual(0.5 / last + 1e-9);
    expect(restAt(rest)).toBeCloseTo(rest, 9);
  }
});

test("a value between two frames lies between their values", () => {
  expect(valueAt([19, 21, 20], 0.5)).toBe(20);
  expect(valueAt([19, 21, 20], 1)).toBe(21);
  expect(valueAt([19, 21, 20], 2)).toBe(20);
});
