import { expect, test } from "bun:test";
import { after, evening, opacityOf, openWindow, pictureOf, setMode, setOutdoor, setPreset, setTarget, type LivingRoom } from "../src/demo/living-room";

const hours = (room: LivingRoom, count: number): LivingRoom => {
  let later = room;
  for (let minute = 0; minute < count * 60; minute += 5) later = after(later, 5);
  return later;
};
const cosy = hours(evening, 2);

test("the evening starts in a room that is too cold and heats", () => {
  expect(evening.room).toBeLessThan(evening.target);
  expect(after(evening, 1).action).toBe("heating");
});

test("the room gets as warm as asked, and no warmer", () => {
  expect(cosy.room).toBeGreaterThan(cosy.target - 0.4);
  let later = evening;
  for (let minute = 0; minute < 600; minute++) {
    later = after(later, 1);
    expect(later.room).toBeLessThan(later.target + 0.15);
  }
});

/** How many minutes the radiator does the same, one stretch after the other. The first and the last are cut off. */
function stretches(room: LivingRoom, minutes: number): { action: string; minutes: number }[] {
  const found: { action: string; minutes: number }[] = [];
  for (let [later, minute] = [room, 0]; minute < minutes; minute++) {
    later = after(later, 1);
    if (found.at(-1)?.action === later.action) found.at(-1)!.minutes++;
    else found.push({ action: later.action, minutes: 1 });
  }
  return found.slice(1, -1);
}

test.each([-15, -2, 8])("in a warm room the radiator rests and heats in turns that a visitor can follow, at %p °C outside", (outdoor) => {
  const minutesToSeeIt = 15;
  const turns = stretches(setOutdoor(cosy, outdoor), 24 * 60);
  expect(new Set(turns.map(({ action }) => action))).toEqual(new Set(["heating", "idle"]));
  for (const { minutes } of turns) expect(minutes).toBeGreaterThanOrEqual(minutesToSeeIt);
});

test("a cold evening is warm within a quarter of a minute of the visitor's time", () => {
  const minutesPerSecond = 5;
  expect(hours(evening, (15 * minutesPerSecond) / 60).room).toBeGreaterThan(evening.target - 0.35);
});

test("an open window pauses the heating, a closed one carries on", () => {
  const airing = after(openWindow(evening, true), 10);
  expect(airing.action).toBe("idle");
  expect(airing.room).toBeLessThan(evening.room);
  expect(airing.target).toBe(evening.target);
  expect(after(openWindow(airing, false), 1).action).toBe("heating");
});

test("a warm day turns the heating off by itself, a cold one turns it on again", () => {
  const summer = after(setOutdoor(evening, 24), 5);
  expect(summer.callForHeat).toBe(false);
  expect(summer.action).toBe("idle");
  expect(summer.mode).toBe("heat");
  expect(after(setOutdoor(summer, -5), 1).callForHeat).toBe(true);
});

test("a preset brings its own temperature, and ending it brings the old one back", () => {
  const away = setPreset(setTarget(evening, 21.5), "away");
  expect(away).toMatchObject({ preset: "away", target: 16 });
  expect(setPreset(setPreset(away, "eco"), "none")).toMatchObject({ preset: "none", target: 21.5 });
});

test("turning the dial ends a preset for good", () => {
  const turned = setTarget(setPreset(evening, "sleep"), 20);
  expect(turned).toMatchObject({ preset: "none", target: 20 });
  expect(setPreset(turned, "none").target).toBe(20);
});

test("a boost ends when the room is warm, and gives back what was set before", () => {
  const boosting = setPreset(setPreset(evening, "eco"), "boost");
  expect(boosting.target).toBe(24);
  let later = boosting;
  let warmest = 0;
  while (later.preset === "boost") {
    later = after(later, 1);
    warmest = Math.max(warmest, later.room);
  }
  expect(warmest).toBeGreaterThan(23.5);
  expect(later).toMatchObject({ preset: "eco", target: 19 });
});

test("a boost ends after two hours at the latest", () => {
  const cold = setOutdoor({ ...evening, room: 5 }, -20);
  expect(hours(setPreset(cold, "boost"), 2).preset).toBe("none");
});

test("switched off, nothing heats", () => {
  const off = after(setMode(evening, "off"), 5);
  expect(off.action).toBe("off");
  expect(off.room).toBeLessThan(evening.room);
});

test("the model shows what the thermostat does", () => {
  expect(pictureOf(evening)).toEqual({ shows: undefined, heats: true });
  expect(pictureOf({ ...cosy, action: "idle" })).toEqual({ shows: undefined, heats: false });
  expect(pictureOf(after(setPreset(evening, "boost"), 1)).shows).toBe("boost");
  expect(pictureOf(setPreset(evening, "away")).shows).toBe("away");
  expect(pictureOf(setPreset(evening, "sleep")).shows).toBe("sleep");
  expect(pictureOf(openWindow(setPreset(evening, "sleep"), true)).shows).toBe("airing");
  expect(pictureOf(after(setOutdoor(openWindow(evening, true), 25), 1)).shows).toBe("summer");
  expect((["cold", "warm", "away", "boost"] as const).map((picture) => opacityOf(picture, setPreset({ ...cosy, room: 21 }, "away")))).toEqual([1, 0, 1, 0]);
  expect(opacityOf("warm", evening)).toBe(1);
});
