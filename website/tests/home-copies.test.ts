import { expect, test } from "bun:test";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, type Element, type Node } from "../checks/page";
import { finishedSite } from "./site";

const site = finishedSite();

function elements(nodes: Node[], matches: (element: Element) => boolean): Element[] {
  return nodes.flatMap((node) => [
    ...(isElement(node) && matches(node) ? [node] : []),
    ...elements(childrenOf(node), matches),
  ]);
}

const withClass = (name: string) => (element: Element) => (attribute(element, "class") ?? "").split(" ").includes(name);
const home = (address = "/") => parse(site.read(address)).childNodes;

test.each([
  ["/", "/index.md"],
  ["/de/", "/de.md"],
])("the Markdown copy of %s keeps every link into the site", (address, file) => {
  const copy = site.read(file);
  const links = elements(elements(home(address), withClass("sl-markdown-content")), ({ tagName }) => tagName === "a")
    .map((link) => attribute(link, "href") ?? "")
    .filter((address) => address.startsWith("/"));
  expect(links.length).toBeGreaterThan(8);
  expect(links.filter((address) => !copy.includes(`](https://better-thermostat.org${address})`))).toEqual([]);
});

test("the labels in the picture stay out of the site search", () => {
  const [stage] = elements(home(), withClass("stage"));
  expect(attribute(stage!, "data-pagefind-ignore")).toBeDefined();
});
