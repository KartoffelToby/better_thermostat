import { expect, test } from "bun:test";
import { chosenLanguage, rememberChoices } from "../src/language/choice";

/** A page with a switch and a form, as far as the script reads it. */
function page({ chose, hash = "" }: { chose?: string; hash?: string } = {}) {
  const kept = new Map(chose ? [[chosenLanguage, chose]] : []);
  const document = new EventTarget();
  rememberChoices({
    document,
    location: { hash },
    localStorage: { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => void kept.set(key, value) },
  });
  const happens = (kind: string, target: object) => {
    const event = new Event(kind);
    Object.defineProperty(event, "target", { value: target });
    document.dispatchEvent(event);
  };
  return { happens, chosen: () => kept.get(chosenLanguage) };
}

const link = (hreflang: string) => ({ hreflang, hash: "" });
/** Something in the page, inside a link of the switch or not. */
const inside = (found: object | null) => ({ closest: (selector: string) => (selector === "[data-languages] a" ? found : null) });

test.each(["click", "auxclick", "contextmenu"])("the language is remembered however a visitor opens it: %s", (kind) => {
  const { happens, chosen } = page();
  happens(kind, inside(link("en")));
  expect(chosen()).toBe("en");
});

test("the other language opens at the heading the visitor is reading", () => {
  const { happens } = page({ hash: "#delays" });
  const german = link("de");
  happens("click", inside(german));
  expect(german.hash).toBe("#delays");
});

test("a click beside the switch chooses nothing", () => {
  const { happens, chosen } = page();
  happens("click", inside(null));
  happens("click", {});
  expect(chosen()).toBeUndefined();
});

test("who sends the German form gets the answer in German, unless they chose a language before", () => {
  const form = { dataset: { answerIn: "de" } };
  const fresh = page();
  fresh.happens("submit", form);
  expect(fresh.chosen()).toBe("de");
  const decided = page({ chose: "en" });
  decided.happens("submit", form);
  expect(decided.chosen()).toBe("en");
});

test("a form that asks for no language changes nothing", () => {
  const { happens, chosen } = page();
  happens("submit", { dataset: {} });
  expect(chosen()).toBeUndefined();
});

test("a browser that keeps nothing still lets the visitor switch", () => {
  const document = new EventTarget();
  rememberChoices({
    document,
    location: { hash: "#delays" },
    get localStorage(): Storage {
      throw new DOMException("denied", "SecurityError");
    },
  });
  const german = link("de");
  const event = new Event("click");
  Object.defineProperty(event, "target", { value: inside(german) });
  expect(() => document.dispatchEvent(event)).not.toThrow();
  expect(german.hash).toBe("#delays");
});
