import { expect, test } from "bun:test";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, joinSpaces, visibleText, type Element, type Node } from "../checks/page";
import shown from "../src/story/film/shown.json";
import { companionOf } from "../src/story/companion";
import { framesPerMove, pins } from "../src/story/pins";
import { heightOf, lineOf, steering } from "../src/story/steering";
import { framesPerShot } from "../src/story/timeline";
import { finishedSite } from "./site";

const { alone, better, target } = steering;
const last = framesPerShot - 1;
const end = (values: readonly number[]) => values.at(-1)!;

test("both rooms start cold, and every frame of the shot has its value", () => {
  for (const { room, valve } of [alone, better]) {
    expect(room).toHaveLength(framesPerShot);
    expect(valve).toHaveLength(framesPerShot);
    expect(room[0]!).toBeLessThan(target - 2.5);
  }
});

test("Better Thermostat brings the room to the target and keeps it there", () => {
  const warm = better.room.findIndex((degrees) => degrees >= target);
  expect(warm).toBeGreaterThan(0);
  for (const degrees of better.room.slice(warm)) expect(Math.abs(degrees - target)).toBeLessThan(0.15);
});

test("the valve alone stops far below the target", () => {
  expect(Math.max(...alone.room)).toBeLessThan(target - 1.5);
});

test("the valve is wide open while the room is cold, and a third open in the end", () => {
  expect(Math.max(...better.valve.slice(0, 20))).toBe(100);
  expect(end(better.valve)).toBeLessThan(40);
  expect(end(better.valve)).toBeGreaterThan(20);
});

test("the film opens the valve as far as the controller did", () => {
  const opening = shown.steers.map(({ open }) => open);
  expect(opening).toHaveLength(last / framesPerMove + 1);
  opening.forEach((open, move) => {
    const around = better.valve.slice(Math.max(0, move * framesPerMove - 3), move * framesPerMove + 4);
    expect(open * 100).toBeGreaterThanOrEqual(Math.min(...around) - 0.01);
    expect(open * 100).toBeLessThanOrEqual(Math.max(...around) + 0.01);
  });
  expect(pins.steers![0]!.counts).toBe(better.valve);
});

test("the small card shows the room of the chart", () => {
  expect(companionOf("steers", end(better.room))).toMatchObject({ action: "heating", target, room: end(better.room) });
  expect(shown.steers.at(-1)!.sofa).toBe(end(better.room));
});

test("a warmer room stands higher in the chart", () => {
  expect(heightOf(21)).toBeLessThan(heightOf(19));
  expect(lineOf(better)).toMatch(/^M0\.0 [\d.]+(L[\d.]+ [\d.]+){108}$/);
});

const site = finishedSite();
const all = (nodes: Node[], matches: (element: Element) => boolean): Element[] =>
  nodes.flatMap((node) => [...(isElement(node) && matches(node) ? [node] : []), ...all(childrenOf(node), matches)]);
const home = parse(site.read("/")).childNodes;
const [chapter] = all(home, (element) => attribute(element, "data-chapter") === "steers");

test("the text of the chapter says what was calculated, and where the numbers come from", () => {
  const text = joinSpaces(visibleText(chapter!));
  expect(text).toContain(`stop at ${Math.round(end(alone.room))} °C`);
  expect(text).toContain("Calculated with our test bench");
});

test("the chart has a description, and its lines are drawn together with the clip", () => {
  const [chart] = all([chapter!], (element) => attribute(element, "role") === "img");
  expect(attribute(chart!, "aria-label")).toContain("With Better Thermostat the room ends at 21 °C. Valve alone the room ends at 19 °C");
  const moving = all([chapter!], (element) => attribute(element, "data-moves") !== undefined).map((element) => Object.keys(JSON.parse(attribute(element, "data-moves")!)));
  expect(moving).toEqual(expect.arrayContaining([["clipPath"], ["--count"], ["translate", "opacity"]]));
});
