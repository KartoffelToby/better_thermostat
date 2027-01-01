import { describe, expect, test } from "bun:test";
import { arranged, type Callout } from "../src/diorama/callouts";
import { openWhileTouched } from "../src/diorama/hint";
import { labels } from "../src/diorama/labels";
import { languageCodes, type Language } from "../src/language/languages";
import { seenAt } from "../src/diorama/view";
import { squareFrom } from "../src/story/framing";
import { track } from "../src/story/track";

/** The cut-out of the model that the page shows: how wide it is, and how high compared to that. */
const screens: Record<string, { width: number; tall: number }> = {
  "large phone": { width: 430, tall: 0.76 },
  phone: { width: 375, tall: 0.76 },
  "small phone": { width: 320, tall: 0.76 },
  "phone on its side": { width: 250, tall: 1 },
  tablet: { width: 430, tall: 1 },
  "large tablet": { width: 690, tall: 1 },
};

/** The sizes in story.css, in pixels. A letter is a bit more than half as wide as it is high. */
const letter = 0.54;
const sizesOn = (width: number) => ({ value: Math.min(16, 0.037 * width), label: Math.max(9.5, Math.min(12.8, 0.031 * width)) });

const turns = Array.from({ length: 126 }, (_, step) => (step / 125 - 0.5) * 2 * Math.PI);

function labelsOn(screen: string, around: number, open = false, language: Language = "en") {
  const { width, tall } = screens[screen]!;
  const size = sizesOn(width);
  const box = { width: (16 / 9) * tall * width, height: tall * width };
  const left = -Math.max(width - box.width, -squareFrom(track.start.focus) * box.width);
  const room = { left, right: left + width };
  const seen = labels.map(({ spot }) => seenAt(spot, box, { around, above: 0 }));
  const callouts: Callout[] = labels.map(({ says, below = false, tells }, index) => {
    const shown = says[open ? says.length - 1 : 0]!;
    const [value, label] = [shown.value[language], shown.label[language]];
    const wide = Math.max(value.length * size.value, tells ? label.length * size.label : 0) * letter + size.value + 2;
    const high = size.value * 1.65 + 2 + (tells ? size.label * 1.3 + 1.6 : 0);
    return { device: seen[index]!, width: wide, height: high, below };
  });
  return { callouts, room, height: box.height, placed: arranged(callouts, room), visible: seen[0]!.share > 0 };
}

const everywhere = Object.keys(screens).flatMap((screen) =>
  turns.flatMap((around) =>
    languageCodes.flatMap((language) =>
      [false, true].map((open) => ({ where: `${screen}, ${language}, turned by ${around.toFixed(2)}, ${open ? "open" : "shut"}`, ...labelsOn(screen, around, open, language) })),
    ),
  ),
).filter(({ visible }) => visible);

describe("while a finger holds the model", () => {
  test("every sensor and every device has a label", () => {
    expect(labels.map(({ says }) => says[0]!.value.en)).toEqual(["Window sensor", "Smart display", "Room sensor", "Radiator valve", "Better Thermostat"]);
  });

  test("no label covers another one or a device, however the model is turned", () => {
    const wrong = everywhere.flatMap(({ where, callouts, placed }) =>
      placed.flatMap(({ left, top }, index) => {
        const [right, bottom] = [left + callouts[index]!.width, top + callouts[index]!.height];
        const covered = placed.filter((other, place) => place > index && left < other.left + callouts[place]!.width && other.left < right && top < other.top + callouts[place]!.height && other.top < bottom);
        const hidden = callouts.filter(({ device: { x, y } }) => x > left && x < right && y > top && y < bottom);
        return covered.length + hidden.length > 0 ? [`${where}: ${labels[index]!.says[0]!.value.en}`] : [];
      }),
    );
    expect(wrong).toEqual([]);
  });

  test("no label is cut off", () => {
    const wrong = everywhere.flatMap(({ where, callouts, placed, room, height }) =>
      placed.flatMap(({ left, top }, index) => {
        const { width, height: high } = callouts[index]!;
        const inside = left >= room.left && left + width <= room.right && top >= 0 && top + high <= height;
        return inside ? [] : [`${where}: ${labels[index]!.says[0]!.value.en}`];
      }),
    );
    expect(wrong).toEqual([]);
  });

  test("a line leads from every device to the edge of its label", () => {
    for (const { callouts, placed } of everywhere) {
      placed.forEach(({ left, top, long, tilt }, index) => {
        const { device, width, height, below } = callouts[index]!;
        const end = { x: device.x + Math.sin(tilt) * long, y: device.y - Math.cos(tilt) * long };
        expect(end.y).toBeCloseTo(below ? top : top + height, 3);
        expect(end.x).toBeGreaterThan(left);
        expect(end.x).toBeLessThan(left + width);
      });
    }
  });

  test.each(languageCodes)("the labels in %s glide along while the model turns, and never jump", (language) => {
    for (const screen of Object.keys(screens)) {
      const small = 0.01;
      const steps = Array.from({ length: 628 }, (_, step) => labelsOn(screen, step * small - Math.PI, false, language)).filter(({ visible }) => visible);
      const way = steps.slice(1).flatMap(({ placed }, step) => placed.map(({ left }, index) => Math.abs(left - steps[step]!.placed[index]!.left)));
      expect(Math.max(...way)).toBeLessThan(screens[screen]!.width / 40);
    }
  });
});

describe("the finger", () => {
  const touch = (kind: string, fingers: number) => Object.assign(new Event(kind), { targetTouches: Array.from({ length: fingers }) });

  function held() {
    const model = new EventTarget();
    const told: boolean[] = [];
    const watching = new AbortController();
    openWhileTouched(model, (on) => told.push(on), watching);
    return { model, told, watching };
  }

  test("shows the labels when it comes and hides them when it goes", () => {
    const { model, told } = held();
    model.dispatchEvent(touch("touchstart", 1));
    expect(told).toEqual([true]);
    model.dispatchEvent(touch("touchend", 0));
    expect(told).toEqual([true, false]);
  });

  test("hides them also when the system takes the touch away", () => {
    const { model, told } = held();
    model.dispatchEvent(touch("touchstart", 1));
    model.dispatchEvent(touch("touchcancel", 0));
    expect(told).toEqual([true, false]);
  });

  test("keeps them while a second finger still holds the model", () => {
    const { model, told } = held();
    model.dispatchEvent(touch("touchstart", 1));
    model.dispatchEvent(touch("touchstart", 2));
    model.dispatchEvent(touch("touchend", 1));
    expect(told.at(-1)).toBe(true);
    model.dispatchEvent(touch("touchend", 0));
    expect(told.at(-1)).toBe(false);
  });

  test("is no longer heard when the model has left the page", () => {
    const { model, told, watching } = held();
    watching.abort();
    model.dispatchEvent(touch("touchstart", 1));
    expect(told).toEqual([]);
  });
});
