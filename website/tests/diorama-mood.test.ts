import { describe, expect, test } from "bun:test";
import { evening, openWindow, setMode, setOutdoor, setPreset, type LivingRoom } from "../src/demo/living-room";
import { differs, lampNames, moodOf, towards, type Mood } from "../src/diorama/mood";

const cosy: LivingRoom = { ...evening, room: 21, action: "idle" };
const seconds = (mood: Mood, target: Mood, count: number): Mood => {
  let now = mood;
  for (let frame = 0; frame < count * 60; frame++) now = towards(now, target, 1 / 60);
  return now;
};

describe("the model of the room", () => {
  test("is lit the same, however warm the room is and however much the radiator heats", () => {
    const rooms = [evening, { ...evening, room: 17 }, cosy, setPreset(evening, "boost"), setMode(evening, "off"), openWindow(evening, true), setOutdoor(evening, -15)];
    const { heat: _, ...light } = moodOf(evening).lamps;
    for (const room of rooms) expect(moodOf(room).lamps).toMatchObject(light);
    expect(light.lamp).toBeGreaterThan(0);
  });

  test("gets warm light from the radiator as soon as it heats, also in a cold room", () => {
    const [idle, heats, boosts] = [moodOf(cosy), moodOf({ ...evening, room: 17 }), moodOf(setPreset(evening, "boost"))];
    expect(heats.lamps.heat).toBeGreaterThan(2 * idle.lamps.heat);
    expect(boosts.lamps.heat).toBeGreaterThan(2 * heats.lamps.heat);
  });

  test("shows on its display what the card of the visitor shows", () => {
    expect(moodOf(evening).display).toBe("heating");
    expect(moodOf(cosy).display).toBe("idle");
    expect(moodOf(setMode(evening, "off")).display).toBe("off");
    expect(moodOf(setPreset(evening, "boost")).display).toBe("boost");
    expect(moodOf(setPreset(cosy, "away")).display).toBe("away");
    expect(moodOf(setPreset(cosy, "sleep")).display).toBe("sleep");
    expect(moodOf(openWindow(cosy, true)).display).toBe("airing");
    expect(moodOf(setOutdoor(cosy, 28)).display).toBe("summer");
  });

  test("sends warm air through the room only while the radiator heats", () => {
    expect(moodOf(evening).warmAir).toBeGreaterThan(0);
    expect(moodOf(cosy).warmAir).toBe(0);
  });

  test("sends more warm air during a boost", () => {
    expect(moodOf(setPreset(evening, "boost")).warmAir).toBeGreaterThan(moodOf(evening).warmAir);
  });

  test("opens the window, lets the cold in and stops the warm air", () => {
    const airing = moodOf(openWindow(evening, true));
    expect(airing).toMatchObject({ window: 1, draught: 1, warmAir: 0 });
    expect(moodOf(evening)).toMatchObject({ window: 0, draught: 0 });
  });

  test("opens the window in summer too, but no cold air comes in", () => {
    const summer = moodOf(openWindow(setOutdoor(evening, 28), true));
    expect(summer).toMatchObject({ window: 1, draught: 0 });
  });

  test("turns the lamp off when somebody goes to bed or leaves", () => {
    expect(moodOf(setPreset(cosy, "sleep")).lamps.lamp).toBe(0);
    expect(moodOf(setPreset(cosy, "away")).lamps.lamp).toBe(0);
  });

  test("has the moon at night and the sun in summer", () => {
    expect(moodOf(setPreset(cosy, "sleep")).lamps.moon).toBeGreaterThan(moodOf(cosy).lamps.moon);
    expect(moodOf(setOutdoor(cosy, 28)).lamps.sun).toBeGreaterThan(0);
    expect(moodOf(cosy).lamps.sun).toBe(0);
  });

  test("shows the hub talking to the radiator while it heats, and the window sensor talking to the hub while the window is open", () => {
    expect(moodOf(evening)).toMatchObject({ orders: 1, reports: 0 });
    expect(moodOf(openWindow(evening, true))).toMatchObject({ orders: 0, reports: 1 });
    expect(moodOf(cosy)).toMatchObject({ orders: 0, reports: 0 });
  });

  test("throws a rainbow into the room only when the sun shines through the crystal", () => {
    expect(moodOf(setOutdoor(cosy, 28)).lamps.rainbow).toBeGreaterThan(0);
    for (const room of [cosy, setPreset(cosy, "sleep"), openWindow(cosy, true)]) expect(moodOf(room).lamps.rainbow).toBe(0);
  });

  test("lets the snow melt before it gets warm outside", () => {
    const snowAt = (outdoor: number) => moodOf(setOutdoor(evening, outdoor)).snow;
    expect(snowAt(-10)).toBe(1);
    expect(snowAt(3)).toBeGreaterThan(0);
    expect(snowAt(3)).toBeLessThan(1);
    expect(snowAt(10)).toBe(0);
  });

  test("never lets it snow above zero degrees", () => {
    expect(moodOf(setOutdoor(evening, -5)).snowfall).toBe(1);
    expect(moodOf(setOutdoor(evening, 3)).snowfall).toBe(0);
  });
});

describe("a change of the mood", () => {
  const [from, to] = [moodOf(cosy), moodOf(openWindow(setPreset(cosy, "sleep"), true))];

  test("does not jump", () => {
    const next = towards(from, to, 1 / 60);
    for (const lamp of lampNames) {
      const whole = Math.abs(to.lamps[lamp] - from.lamps[lamp]);
      expect(Math.abs(next.lamps[lamp] - from.lamps[lamp])).toBeLessThanOrEqual(whole * 0.15);
    }
    expect(next.window).toBeLessThan(0.15);
  });

  test("turns the display over at once, as a real one does", () => {
    expect(towards(from, to, 1 / 60).display).toBe("airing");
    expect(differs(moodOf(cosy), moodOf(setMode(cosy, "off")))).toBe(true);
  });

  test("is plain to see when a window opens, but not while the room slowly gets warmer", () => {
    expect(differs(from, moodOf(openWindow(cosy, true)))).toBe(true);
    expect(differs(moodOf({ ...evening, room: 19 }), moodOf({ ...evening, room: 19.05 }))).toBe(false);
  });

  test("ends exactly at the new one, so that the model can rest", () => {
    expect(seconds(from, to, 6)).toEqual(to);
  });
});
