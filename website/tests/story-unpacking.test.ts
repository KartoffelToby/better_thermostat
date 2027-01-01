import { expect, test } from "bun:test";
import { framesPerKey } from "../src/story/reel";
import { wantedAround } from "../src/story/shot";

const middle = 5 * framesPerKey + 3;

test("the group of the frame on the screen is unpacked first, then the way ahead", () => {
  expect(wantedAround(middle, 1)).toEqual([5, 6, 7, 4]);
});

test("scrolling back unpacks the groups before it", () => {
  expect(wantedAround(middle, -1)).toEqual([5, 4, 3, 6]);
});

test("nothing is wanted before the first frame", () => {
  expect(wantedAround(0, -1)).toEqual([0, 1]);
});
