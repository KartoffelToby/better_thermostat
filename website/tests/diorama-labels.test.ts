import { describe, expect, test } from "bun:test";
import { seenAt, type Spot } from "../src/diorama/view";
import { frame } from "../src/story/framing";

const spots: Spot[] = ["contact", "hub"];
const phone = { width: 375, height: 320 };
const turned = (around: number) => ({ around, above: 0 });

test("the rings stand far enough apart for a finger, also on a phone", () => {
  const widthOfAFinger = 44;
  const [contact, hub] = spots.map((spot) => seenAt(spot, phone, turned(0)));
  expect(Math.hypot(contact!.x - hub!.x, contact!.y - hub!.y)).toBeGreaterThan(widthOfAFinger);
});

describe.each(spots)("the label of the %s", (spot) => {
  test("points into the picture, on a wide screen and on a phone", () => {
    for (const box of [frame, phone]) {
      const { x, y, share } = seenAt(spot, box, turned(0));
      expect(x).toBeGreaterThan(0);
      expect(x).toBeLessThan(box.width);
      expect(y).toBeGreaterThan(0);
      expect(y).toBeLessThan(box.height);
      expect(share).toBe(1);
    }
  });

  test("moves with the device while the model turns", () => {
    expect(Math.abs(seenAt(spot, frame, turned(0.6)).x - seenAt(spot, frame, turned(0)).x)).toBeGreaterThan(50);
  });

  test("is gone while a wall hides the device", () => {
    expect(seenAt(spot, frame, turned(Math.PI)).share).toBe(0);
  });
});
