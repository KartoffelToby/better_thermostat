import { expect, test } from "bun:test";
import { followVisitor } from "../src/language/follow-visitor";
import { chosenLanguage } from "../src/language/choice";
import { inLanguage, languageOf, pageOf } from "../src/language/languages";

test.each([
  ["", "en", ""],
  ["index", "en", "index"],
  ["faq/window-sensor", "en", "faq/window-sensor"],
  ["de", "de", ""],
  ["de/faq/window-sensor", "de", "faq/window-sensor"],
  ["deep-explanations/summer-mode", "en", "deep-explanations/summer-mode"],
] as const)("the page %p is in %s and shows %p", (id, language, page) => {
  expect(languageOf(id)).toBe(language);
  expect(pageOf(id)).toBe(page);
});

test.each([
  ["en", "/", "/"],
  ["de", "/", "/de/"],
  ["en", "/faq/window-sensor/", "/faq/window-sensor/"],
  ["de", "/faq/window-sensor/#delays", "/de/faq/window-sensor/#delays"],
] as const)("in %s the address %s is %s", (language, address, expected) => {
  expect(inLanguage(language, address)).toBe(expected);
});

interface Visit {
  speaks?: string[];
  chose?: string;
  address?: string;
  storage?: "blocked";
}

/** Opens an English page as a visitor would, and says where the browser ends up. */
function opened({ speaks = [], chose, address = "/faq/window-sensor/?from=ha#delays", storage }: Visit): string {
  const { pathname, search, hash } = new URL(address, "https://better-thermostat.org");
  let at = address;
  followVisitor(
    {
      navigator: { languages: speaks },
      location: { pathname, search, hash, replace: (to: string | URL) => void (at = String(to)) },
      get localStorage(): Pick<Storage, "getItem"> {
        if (storage === "blocked") throw new DOMException("denied", "SecurityError");
        return { getItem: (key) => (key === chosenLanguage ? (chose ?? null) : null) };
      },
    },
    chosenLanguage,
    ["de"],
  );
  return at;
}

const stays = "/faq/window-sensor/?from=ha#delays";
const german = `/de${stays}`;

test.each([
  ["a German browser", { speaks: ["de-DE", "de", "en"] }, german],
  ["a browser from Austria", { speaks: ["de-AT"] }, german],
  ["an English browser", { speaks: ["en-US", "en"] }, stays],
  ["a browser that prefers English to German", { speaks: ["en-GB", "de"] }, stays],
  ["a French browser that knows German better than English", { speaks: ["fr", "de", "en"] }, german],
  ["a browser without one of our languages", { speaks: ["fr-FR", "it"] }, stays],
  ["a browser that says nothing", {}, stays],
  ["a German browser after the visitor chose English", { speaks: ["de"], chose: "en" }, stays],
  ["an English browser after the visitor chose German", { speaks: ["en"], chose: "de" }, german],
  ["a choice that is no language of ours", { speaks: ["de"], chose: "//evil.example" }, german],
  ["a browser that lets nobody remember the choice", { speaks: ["de"], storage: "blocked" }, stays],
] as const)("%s opens the right language", (_, visit, expected) => {
  expect(opened(visit as Visit)).toBe(expected);
});
