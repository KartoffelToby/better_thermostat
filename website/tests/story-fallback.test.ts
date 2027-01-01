import { expect, test } from "bun:test";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, type Element, type Node } from "../checks/page";
import { finishedSite } from "./site";

interface Browser {
  calm?: boolean;
  saving?: boolean;
  unpacking?: boolean;
  phone?: boolean;
}

function windowOf({ calm = false, saving = false, unpacking = true, phone = false }: Browser) {
  return {
    matchMedia: (query: string) => ({ matches: query.includes("reduce") ? calm : !phone }),
    navigator: { connection: { saveData: saving } },
    ...(unpacking && { VideoDecoder: () => undefined }),
  };
}

function find(nodes: Node[], matches: (element: Element) => boolean): Element | undefined {
  for (const node of nodes) {
    const found = isElement(node) && matches(node) ? node : find(childrenOf(node), matches);
    if (found) return found;
  }
  return undefined;
}

const story = () => find(parse(finishedSite().read("/")).childNodes, ({ tagName }) => tagName === "bt-story")!;

/** Runs the script the page carries inside the story, the way the browser does while it reads the page. */
function decisionIn(browser: Browser): unknown {
  const script = find(childrenOf(story()), ({ tagName }) => tagName === "script")!;
  const code = childrenOf(script).map((text) => ("value" in text ? text.value : "")).join("");
  const decisions: Record<string, unknown> = {};
  const classList = { toggle: (name: string, on: unknown) => (decisions[name] = on) };
  new Function("document", "window", code)({ currentScript: { parentElement: { classList } } }, windowOf(browser));
  return decisions.live;
}

test("the page starts with still pictures and lets only a script change that", () => {
  expect(attribute(story(), "class")!.split(" ")).not.toContain("live");
});

test("the film runs when the browser can play it and the visitor did not object", () => {
  expect(decisionIn({})).toBe(true);
});

test("a phone scrolls past pictures of its own instead of winding on the film", () => {
  expect(decisionIn({ phone: true })).toBe(false);
});

test("the still pictures stay for less motion, for less data and in a browser that cannot play the film", () => {
  expect(decisionIn({ calm: true })).toBe(false);
  expect(decisionIn({ saving: true })).toBe(false);
  expect(decisionIn({ unpacking: false })).toBe(false);
});
