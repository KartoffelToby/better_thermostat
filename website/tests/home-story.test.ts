import { expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, joinSpaces, visibleText, type Element, type Node } from "../checks/page";
import { chapterNames } from "../src/story/timeline";
import { finishedSite } from "./site";

const site = finishedSite();
const home = () => parse(site.read("/")).childNodes;

function elements(nodes: Node[], matches: (element: Element) => boolean): Element[] {
  return nodes.flatMap((node) => [
    ...(isElement(node) && matches(node) ? [node] : []),
    ...elements(childrenOf(node), matches),
  ]);
}

const named = (name: string) => (element: Element) => element.tagName === name;
const chapters = () => elements(home(), (element) => attribute(element, "data-chapter") !== undefined);
const textOf = (element: Element) => joinSpaces(visibleText(element));

test("the page tells the chapters in the order the pictures follow", () => {
  expect(chapters().map((chapter) => attribute(chapter, "data-chapter"))).toEqual([...chapterNames]);
});

test("every chapter is readable without the moving picture", () => {
  for (const chapter of chapters()) {
    const headings = elements([chapter], ({ tagName }) => tagName === "h1" || tagName === "h2");
    const stills = elements([chapter], (element) => attribute(element, "class")?.split(" ").includes("still") ?? false);
    expect(headings).toHaveLength(1);
    expect(textOf(chapter).length).toBeGreaterThan(60);
    expect(stills).toHaveLength(1);
    const [still] = elements(stills, named("img"));
    expect(attribute(still!, "alt")!.length).toBeGreaterThan(20);
    expect(existsSync(join(site.directory, attribute(still!, "src")!))).toBe(true);
  }
});

test("a chapter says one thing in a few words", () => {
  const long = chapters()
    .flatMap((chapter) => elements([chapter], named("p")))
    .map(textOf)
    .filter((text) => text.split(" ").length > 28);
  expect(long).toEqual([]);
});

test("the visitor can turn the original card and change the world around it", () => {
  const [demo] = elements(home(), named("bt-demo"));
  const buttons = elements([demo!], named("button"));
  expect(buttons.map(textOf)).toEqual(["Open the window", "Boost", "Leave home", "Go to bed"]);
  expect(buttons.every((button) => attribute(button, "aria-pressed") === "false")).toBe(true);
  const names = elements([demo!], named("input")).map((input) => attribute(input, "name"));
  expect(names).toEqual(["size", "size", "outdoor"]);
});

test("the tour covers what people ask about first", () => {
  const story = chapters().map(textOf).join(" ").toLowerCase();
  for (const topic of ["any room sensor", "learns", "every valve", "winter", "summer", "window open", "nobody home", "boost", "sleep", "something is wrong", "do not pay for", "no subscription"]) {
    expect(story).toContain(topic);
  }
});

test("the page has one main heading", () => {
  expect(elements(home(), named("h1"))).toHaveLength(1);
});

test("the film is loaded after the page and not with it", () => {
  const loaded = elements(home(), ({ tagName }) => tagName === "script" || tagName === "link")
    .map((element) => attribute(element, "src") ?? attribute(element, "href") ?? "")
    .filter((address) => address.startsWith("/_astro/"));
  expect(loaded.length).toBeGreaterThan(0);
  expect(loaded.filter((address) => address.endsWith(".reel"))).toEqual([]);
});

test("the Markdown copy of the page tells the same story", () => {
  const copy = joinSpaces(site.read("/index.md").replace(/[*_]/g, ""));
  for (const chapter of chapters().slice(1)) {
    const [heading] = elements([chapter], named("h2"));
    expect(copy).toContain(textOf(heading!));
  }
});

test("the long list of functions has a page of its own", () => {
  expect(elements(home(), named("table"))).toEqual([]);
  const links = elements(home(), named("a")).map((link) => attribute(link, "href"));
  expect(links).toContain("/setup/features/");
  const features = site.read("/setup/features/");
  for (const name of ["Direct Valve Based", "TPI Controller", "Valve Max Opening", "run_valve_maintenance"]) {
    expect(features).toContain(name);
  }
});
