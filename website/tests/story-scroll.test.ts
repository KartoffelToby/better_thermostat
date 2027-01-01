import { expect, test } from "bun:test";
import { follow, progressOf } from "../src/story/scroll";

const threeScreens = [
  { top: 0, height: 800 },
  { top: 800, height: 1000 },
  { top: 1800, height: 1000 },
];
const scrolledTo = (y: number, line = 400) =>
  progressOf(threeScreens.map(({ top, height }) => ({ top: top - y, height })), line);

test("the progress counts the chapters that passed the reading line", () => {
  expect(scrolledTo(0)).toBeCloseTo(0.5);
  expect(scrolledTo(400)).toBeCloseTo(1);
  expect(scrolledTo(900)).toBeCloseTo(1.5);
  expect(scrolledTo(1400)).toBeCloseTo(2);
});

test("the progress stays within the story", () => {
  expect(scrolledTo(-5000)).toBe(0);
  expect(scrolledTo(9000)).toBe(3);
  expect(progressOf([], 400)).toBe(0);
});

test("the picture follows the scroll position at the same pace on slow and fast screens", () => {
  let [fast, slow] = [0, 0];
  for (let frame = 0; frame < 24; frame++) fast = follow(fast, 1, 1 / 120);
  for (let frame = 0; frame < 6; frame++) slow = follow(slow, 1, 1 / 30);
  expect(fast).toBeCloseTo(slow, 6);
  expect(fast).toBeGreaterThan(0.5);
  expect(fast).toBeLessThan(1);
});

test("the picture arrives at the scroll position and then rests", () => {
  expect(follow(2, 2, 1 / 60)).toBe(2);
  expect(follow(1.99999, 2, 1 / 60)).toBe(2);
});
