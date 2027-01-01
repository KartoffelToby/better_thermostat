import { existsSync } from "node:fs";
import { join } from "node:path";
import { parse } from "parse5";
import { inLanguage, languageCodes } from "../src/language/languages";
import { addressOf, contentOf, filesOf } from "./files";
import {
  attribute,
  childrenOf,
  isElement,
  stylesIn,
  visibleText,
  type Element,
  type Node,
} from "./page";

const website = new URL("https://better-thermostat.org");

const loadingAttributes = new Map([
  ["img", ["src", "srcset"]],
  ["source", ["src", "srcset"]],
  ["video", ["src", "poster"]],
  ["audio", ["src"]],
  ["track", ["src"]],
  ["input", ["src"]],
  ["image", ["href"]],
  ["use", ["href"]],
  ["script", ["src"]],
  ["iframe", ["src"]],
  ["embed", ["src"]],
  ["object", ["data"]],
]);
const loadingRelations = /(?:^|\s)(?:stylesheet|icon|apple-touch-icon|manifest|preload|modulepreload|prefetch|preconnect|dns-prefetch)(?:\s|$)/i;

const cssReference = /(?:url\(\s*|@import\s*(?=["']))(?:"([^"]*)"|'([^']*)'|([^\s"'()]+))/gi;
const cssImageSet = /image-set\(([^;{}]*)/gi;
const quoted = /"([^"]*)"|'([^']*)'/g;

const capturedBy = (pattern: RegExp, text: string): string[] =>
  [...text.matchAll(pattern)].map(([, ...groups]) => groups.find((group) => group !== undefined) ?? "");

const addressesInCss = (css: string): string[] => [
  ...capturedBy(cssReference, css),
  ...capturedBy(cssImageSet, css).flatMap((candidates) => capturedBy(quoted, candidates)),
];

const candidatesOf = (srcset: string): string[] => srcset.replace(/(^|[\s,])data:\S*/gi, "$1").split(/[\s,]+/);

function attributesLoadedBy(element: Element): string[] {
  if (element.tagName === "link") return loadingRelations.test(attribute(element, "rel") ?? "") ? ["href"] : [];
  return loadingAttributes.get(element.tagName) ?? [];
}

function addressesLoadedBy(node: Node): string[] {
  if (!isElement(node)) return [];
  const values = attributesLoadedBy(node).flatMap((name) => {
    const value = attribute(node, name) ?? "";
    return name === "srcset" ? candidatesOf(value) : [value];
  });
  const css = [attribute(node, "style") ?? "", ...stylesIn([node])];
  return [...values, ...css.flatMap(addressesInCss), ...childrenOf(node).flatMap(addressesLoadedBy)];
}

function foreignHost(value: string): string[] {
  const address = URL.parse(value, website);
  return address && /^https?:$/.test(address.protocol) && address.hostname !== website.hostname ? [address.hostname] : [];
}

function addressesIn(directory: string, file: string): string[] {
  const content = contentOf(directory, file);
  if (file.endsWith(".css")) return addressesInCss(content);
  return parse(content, { scriptingEnabled: false }).childNodes.flatMap(addressesLoadedBy);
}

const hostNamesIn = (text: string): string[] =>
  (text.toLowerCase().match(/[a-z0-9_.-]+/g) ?? []).map((word) => word.replace(/^\.+|\.+$/g, ""));

const privacyPages = languageCodes.map((language) => inLanguage(language, "/privacy/"));

function hostsNamedIn(directory: string, address: string): Set<string> {
  const file = `${address.slice(1)}index.html`;
  if (!existsSync(join(directory, file))) return new Set();
  const page = parse(contentOf(directory, file), { scriptingEnabled: false });
  return new Set(hostNamesIn(page.childNodes.map(visibleText).join(" ")));
}

/** Every foreign host that a page loads from and that a privacy page, in one of the languages, does not name. */
export function unnamedHosts(directory: string): string[] {
  const named = privacyPages.map((address) => ({ address, hosts: hostsNamedIn(directory, address) }));
  return filesOf(directory, "**/*.{html,css}").flatMap((file) =>
    [...new Set(addressesIn(directory, file).flatMap(foreignHost))]
      .flatMap((host) => named.filter(({ hosts }) => !hosts.has(host)).map(({ address }) => `${addressOf(file)}: loads from ${host}, which ${address} does not name`)),
  );
}
