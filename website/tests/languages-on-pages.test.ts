import { describe, expect, test } from "bun:test";
import { parse } from "parse5";
import { attribute, childrenOf, isElement, type Element, type Node } from "../checks/page";
import { inLanguage, languageCodes, languageOf, pageOf } from "../src/language/languages";
import { finishedSite } from "./site";

const site = finishedSite();
const origin = "https://better-thermostat.org";
const isRedirect = (address: string) => site.read(address).includes('http-equiv="refresh"');
const addresses = site.pages().filter((address) => !isRedirect(address) && address !== "/404.html");
const english = addresses.filter((address) => !address.startsWith("/de/"));
const isDeveloperPage = (address: string) => address.includes("/internals/");

function all(nodes: Node[], matches: (element: Element) => boolean): Element[] {
  return nodes.flatMap((node) => [
    ...(isElement(node) && matches(node) ? [node] : []),
    ...all(childrenOf(node), matches),
  ]);
}

const pages = new Map(addresses.map((address) => [address, parse(site.read(address)).childNodes]));
const on = (address: string, matches: (element: Element) => boolean) => all(pages.get(address)!, matches);
const tag = (name: string) => (element: Element) => element.tagName === name;
const href = (element: Element | undefined) => element && attribute(element, "href");
const linkTo = (address: string, kind: string, language?: string) =>
  on(address, (element) => element.tagName === "link" && attribute(element, "rel") === kind && attribute(element, "hreflang") === language).map(href);
const languageOfAddress = (address: string) => languageOf(address.slice(1));

test("every page exists in every language, at the same address below the language", () => {
  expect(english.length).toBeGreaterThan(45);
  expect(addresses.toSorted()).toEqual(english.flatMap((address) => languageCodes.map((code) => inLanguage(code, address))).toSorted());
});

test("every page says which language it is in", () => {
  for (const address of addresses) expect(attribute(on(address, tag("html"))[0]!, "lang")).toBe(languageOfAddress(address));
});

test("every translated page says where the other language is", () => {
  for (const address of addresses.filter((page) => !isDeveloperPage(page))) {
    const inEnglish = address.replace(/^\/de\//, "/");
    expect(linkTo(address, "alternate", "en")).toEqual([origin + inEnglish]);
    expect(linkTo(address, "alternate", "de")).toEqual([origin + inLanguage("de", inEnglish)]);
    expect(linkTo(address, "alternate", "x-default")).toEqual([origin + inEnglish]);
  }
});

const isSwitch = (element: Element) => element.tagName === "nav" && attribute(element, "data-languages") !== undefined;

test("the switch leads to the same page in the other language, on every page and also without JavaScript", () => {
  for (const address of addresses) {
    const switches = on(address, isSwitch);
    expect(switches.length).toBeGreaterThan(0);
    const inEnglish = address.replace(/^\/de\//, "/");
    for (const nav of switches) {
      const links = all([nav], tag("a"));
      expect(links.map((link) => attribute(link, "href"))).toEqual(languageCodes.map((code) => inLanguage(code, inEnglish)));
      expect(links.map((link) => attribute(link, "hreflang"))).toEqual(languageCodes);
      expect(links.filter((link) => attribute(link, "aria-current") === "true").map((link) => attribute(link, "lang"))).toEqual([languageOfAddress(address)]);
    }
  }
});

test("no page mixes its language with another one", () => {
  const mixed = addresses
    .filter((address) => !(address.startsWith("/de/") && isDeveloperPage(address)))
    .flatMap((address) => {
      const inSwitches = new Set(on(address, isSwitch).flatMap((nav) => all([nav], () => true)));
      return on(address, (element) => element.tagName !== "html" && !inSwitches.has(element) && attribute(element, "lang") !== undefined && attribute(element, "lang") !== languageOfAddress(address))
        .map((element) => `${address}: <${element.tagName} lang="${attribute(element, "lang")}">`);
    });
  expect(mixed).toEqual([]);
});

test("a page and its translation have the same anchors", () => {
  const anchors = (address: string) => on(address, ({ tagName }) => /^h[1-6]$/.test(tagName)).map((heading) => attribute(heading, "id"));
  for (const address of english) expect([address, anchors(inLanguage("de", address))]).toEqual([address, anchors(address)]);
});

test("a German page leads to German pages only", () => {
  const isOurs = (address = "") => /^\/(?!\/|_astro\/)[^.]*$/.test(address);
  const leaving = addresses
    .filter((address) => address.startsWith("/de/") && !isDeveloperPage(address))
    .flatMap((address) => {
      const inSwitches = new Set(on(address, isSwitch).flatMap((nav) => all([nav], tag("a"))));
      return on(address, tag("a"))
        .filter((link) => !inSwitches.has(link) && isOurs(href(link)) && !href(link)!.startsWith("/de/"))
        .map((link) => `${address}: ${href(link)}`);
    });
  expect(leaving).toEqual([]);
});

describe("the developer pages, which are only in English", () => {
  const untranslated = addresses.filter((address) => address.startsWith("/de/") && isDeveloperPage(address));

  test("say so on their German address", () => {
    expect(untranslated.length).toBeGreaterThan(5);
    for (const address of untranslated) expect(site.read(address)).toContain("noch nicht in deiner Sprache verfügbar");
  });

  test("are one page for search engines", () => {
    const sitemap = site.read("/sitemap-0.xml");
    for (const address of untranslated) {
      const inEnglish = address.replace("/de/", "/");
      for (const page of [address, inEnglish]) {
        expect(linkTo(page, "canonical")).toEqual([origin + inEnglish]);
        for (const language of [...languageCodes, "x-default"]) expect(linkTo(page, "alternate", language)).toEqual([]);
      }
      expect(sitemap).not.toContain(`<loc>${origin}${address}</loc>`);
    }
  });
});

test("the sitemap names every other page in both languages", () => {
  const sitemap = site.read("/sitemap-0.xml");
  for (const address of english.filter((page) => !isDeveloperPage(page))) {
    for (const code of languageCodes) expect(sitemap).toContain(`<loc>${origin}${inLanguage(code, address)}</loc>`);
  }
});

test("only an English page follows the language of the browser", () => {
  const follows = (address: string) => site.read(address).includes("function followVisitor") || /\)\(window,\s*"bt-language"/.test(site.read(address));
  for (const address of addresses) expect([address, follows(address)]).toEqual([address, languageOfAddress(address) === "en"]);
  expect(follows("/404.html")).toBe(false);
});

test("the lists for language models stay English, and every German page has a copy of its own", () => {
  for (const file of ["/llms.txt", "/llms-full.txt"]) expect(site.read(file)).not.toContain(`${origin}/de/`);
  expect(site.read("/de/faq/window-sensor.md")).toContain(`Source: ${origin}/de/faq/window-sensor/`);
  expect(site.read("/de.md")).toContain(`Source: ${origin}/de/`);
});

test("the menu is in the language of the page", () => {
  const menu = (address: string) => on(address, (element) => element.tagName === "a" && attribute(element, "href")?.endsWith("/setup/presence/") === true);
  const text = (node: Node): string => ("value" in node ? node.value : childrenOf(node).map(text).join(""));
  expect(menu("/faq/window-sensor/").map(text).join()).toContain("Presence");
  expect(menu("/de/faq/window-sensor/").map(text).join()).toContain("Anwesenheit");
  expect(pageOf("de/setup/presence")).toBe("setup/presence");
});

test("a shared link describes its picture in the language of the page", () => {
  const described = (address: string) => on(address, (element) => element.tagName === "meta" && attribute(element, "property") === "og:image:alt").map((meta) => attribute(meta, "content"));
  expect(described("/faq/debugging/")).toEqual(["Better Thermostat logo: Smart TRV control for Home Assistant"]);
  expect(described("/de/faq/debugging/")).toEqual(["Logo von Better Thermostat: kluge Heizkörpersteuerung für Home Assistant"]);
});
