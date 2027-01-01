import { describe, expect, test } from "bun:test";
import { fresh, paced, type Pace } from "../src/diorama/pace";

/** How long a device takes for a picture that is drawn this finely. */
type Device = (share: number) => number;

const quick: Device = () => 34;
const slowCard: Device = (share) => 10 + 60 * share * share;
const verySlowCard: Device = (share) => 10 + 150 * share * share;
const busyElsewhere: Device = () => 120;
const longTime = 600;

const after = (pace: Pace, pictures: number, device: Device): Pace => {
  let now = pace;
  for (let picture = 0; picture < pictures; picture++) now = paced(now, device(now.share));
  return now;
};

describe("the sharpness of the model", () => {
  test("stays as it is while the pictures come quickly", () => {
    expect(after(fresh, longTime, quick).share).toBe(1);
  });

  test("gives way on a device that is faster with a coarser model", () => {
    const { share } = after(fresh, longTime, slowCard);
    expect(share).toBeLessThan(1);
    expect(slowCard(share)).toBeLessThan(45);
  });

  test("goes down only as far as it has to, and never so far that the room cannot be recognised", () => {
    const [some, most] = [after(fresh, longTime, slowCard).share, after(fresh, longTime, verySlowCard).share];
    expect(most).toBeLessThan(some);
    expect(most).toBeGreaterThanOrEqual(0.5);
  });

  test("comes back when a coarser model is no faster, and stays there", () => {
    const settled = after(fresh, longTime, busyElsewhere);
    expect(settled.share).toBe(1);
    for (let picture = 0, now = settled; picture < longTime; picture++) {
      now = paced(now, busyElsewhere(now.share));
      expect(now.share).toBe(1);
    }
  });

  test("does not mind the slow start, when the graphics card still gets everything", () => {
    expect(after(after(fresh, 20, busyElsewhere), longTime, quick).share).toBe(1);
  });

  test("does not mind a pause, and a single picture that is late", () => {
    let pace = after(fresh, 60, quick);
    for (let turn = 0; turn < 40; turn++) pace = after(paced(pace, turn % 2 ? 5000 : 90), 8, quick);
    expect(pace.share).toBe(1);
  });
});
