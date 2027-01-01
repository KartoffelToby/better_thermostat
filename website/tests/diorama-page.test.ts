import { describe, expect, test } from "bun:test";
import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, type Element, type Node } from "../checks/page";
import scene from "../src/diorama/model/scene.json";
import { lampNames } from "../src/diorama/mood";
import { finishedSite } from "./site";

const all = (nodes: Node[], tag: string): Element[] =>
  nodes.flatMap((node) => [...(isElement(node) && node.tagName === tag ? [node] : []), ...all(childrenOf(node), tag)]);

const site = finishedSite();
const home = parse(site.read("/")).childNodes;
const models = all(home, "bt-diorama");
const state = (picture: Element) => attribute(picture, "data-model");
const shownIn = (model: Element) => childrenOf(model).filter((node): node is Element => isElement(node) && node.tagName === "img");

const files = join(site.directory, "_astro");
const kilobytes = (names: string[]) => names.reduce((sum, name) => sum + statSync(join(files, name)).size, 0) / 1024;
const built = readdirSync(files);
/** Astro and the worker put the fingerprint behind a different sign. */
const fileOf = (part: string) => built.find((name) => name.startsWith(part.replace(/\.\w+$/, "")) && /^[-.]/.test(name.slice(part.lastIndexOf("."))) && name.endsWith(part.slice(part.lastIndexOf("."))));
const worker = built.filter((name) => /^model\.worker.*\.js$/.test(name));

describe("the page before the live model is there", () => {
  test("shows the picture of the evening, at the top and beside the film", () => {
    expect(models).toHaveLength(2);
    for (const model of models) expect(shownIn(model).map(state)).toEqual(["cold", "warm"]);
  });

  test("keeps the pictures of the other states back, because only few visitors need them", () => {
    for (const model of models) {
      expect(all(all([model], "template"), "img").map(state)).toEqual(["boost", "away", "sleep", "airing", "summer"]);
    }
  });

  test("describes the model once", () => {
    const texts = models.flatMap((model) => all([model], "img")).map((picture) => attribute(picture, "alt"));
    expect(texts.filter(Boolean)).toHaveLength(1);
  });
});

describe("the labels of the model", () => {
  const rings = models.map((model) => all([model], "button"));

  test("wait behind a ring that has a name", () => {
    for (const list of rings) {
      expect(list.map((ring) => attribute(ring, "aria-label"))).toEqual(["Window sensor", "Better Thermostat"]);
      expect(list.every((ring) => attribute(ring, "aria-expanded") === "false")).toBe(true);
    }
  });

  test("of the other devices have no ring for a mouse, only one that shows while a finger holds the model", () => {
    const spots = models.map((model) => all([model], "div").filter((pin) => all([pin], "button").length === 0).map((pin) => attribute(pin, "data-spot")));
    expect(spots).toEqual([["display", "sensor", "valve"], ["display", "sensor", "valve"]]);
  });

  test("are reached with the keyboard only where the model is not mere decoration", () => {
    expect(rings.map((list) => list.map((ring) => attribute(ring, "tabindex")))).toEqual([["-1", "-1"], [undefined, undefined]]);
  });
});

describe("the live model", () => {
  test("has its light calculated for every lamp", () => {
    expect(Object.keys(scene.brightest).sort()).toEqual([...lampNames].sort());
    for (const name of lampNames) expect(fileOf(`light-${name}.webp`)).toBeDefined();
  });

  test("runs beside the page, and the page itself never loads three.js", async () => {
    expect(worker).toHaveLength(1);
    const scripts = built.filter((name) => name.endsWith(".js") && !worker.includes(name));
    for (const name of scripts) expect(await Bun.file(join(files, name)).text()).not.toContain("WebGLRenderer");
  });

  test("is small enough for a phone", () => {
    const model = join(import.meta.dir, "../src/diorama/model");
    const builtIntoTheScript = 4096;
    const parts = readdirSync(model).filter((name) => !name.endsWith(".json") && statSync(join(model, name)).size > builtIntoTheScript);
    const sent = [...parts.map(fileOf), ...worker];
    expect(sent.every((name) => name && existsSync(join(files, name)))).toBe(true);
    expect(kilobytes(sent as string[])).toBeLessThan(4000);
  });
});
