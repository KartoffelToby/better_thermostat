import { parse } from "parse5";
import { languageOf, type Language } from "../src/language/languages";
import { advertisingMark, requiredSentence } from "../src/paid-links/advertising";
import { amazonLink, stores, type Store } from "../src/paid-links/amazon";
import { amazonHostsIn, isAmazonHost } from "./amazon-hosts";
import { addressOf, contentOf, filesOf, textFilesBesidePages } from "./files";
import {
  attribute,
  childrenOf,
  isElement,
  isHidden,
  isHtml,
  joinSpaces,
  visibleText,
  words,
  type Element,
  type Node,
} from "./page";

const website = "https://better-thermostat.org";
const requiredRel = ["sponsored", "nofollow", "noopener"];

function addressFault(address: URL): string | undefined {
  const entry = Object.entries(stores).find(([, { host }]) => host === address.host);
  if (!entry) {
    return `opens ${address.host}, which is no store with a tracking ID in src/paid-links/amazon.ts`;
  }
  const [store, { trackingId }] = entry;
  if (address.searchParams.get("tag") !== trackingId) return `does not carry the tracking ID ${trackingId}`;
  return address.href === builtAddress(store as Store, address)
    ? undefined
    : "was not built by src/paid-links/amazon.ts: it opens something else than one product or one search, or has more parameters";
}

function builtAddress(store: Store, address: URL): string | undefined {
  const productNumber = /^\/dp\/([^/]+)$/.exec(address.pathname)?.[1];
  const searchTerm = address.pathname === "/s" ? address.searchParams.get("k") : undefined;
  try {
    return amazonLink({ store, productNumber, searchTerm: searchTerm ?? undefined });
  } catch {
    return undefined;
  }
}

function hasMarkBeside(link: Element, language: Language): boolean {
  const siblings = link.parentNode ? childrenOf(link.parentNode) : [];
  const next = siblings
    .slice(siblings.indexOf(link) + 1)
    .find((node) => isElement(node) || ("value" in node && node.value.trim() !== ""));
  return (
    next !== undefined &&
    isElement(next) &&
    ["small", "span"].includes(next.tagName) &&
    joinSpaces(visibleText(next)) === advertisingMark[language]
  );
}

function linkFaults(link: Element, address: URL, textAbove: string, language: Language): string[] {
  const rel = words(attribute(link, "rel")?.toLowerCase());
  const fault = addressFault(address);
  return [
    ...(fault ? [fault] : []),
    ...(requiredRel.every((word) => rel.includes(word)) ? [] : [`has no rel="${requiredRel.join(" ")}"`]),
    ...(hasMarkBeside(link, language) ? [] : [`has no visible mark "${advertisingMark[language]}" right after it`]),
    ...(textAbove.includes(requiredSentence[language])
      ? []
      : [`has no required sentence "${requiredSentence[language]}" above it on the page`]),
  ].map((text) => `the link ${address.href} ${text}`);
}

function addressesOf(element: Element, link: URL | undefined): string[] {
  const code = ["script", "style"].includes(element.tagName)
    ? childrenOf(element).map((node) => ["", "value" in node ? node.value : ""] as const)
    : [];
  const values = element.attrs
    .filter(({ name }) => !(link && name === "href"))
    .map(({ name, value }) => [` ${name}`, value] as const);
  return [...code, ...values].flatMap(([place, value]) =>
    [...new Set([...amazonHostsIn(value), ...openedHost(value)])].map(
      (host) => `<${element.tagName}${place}> holds the Amazon address ${host}, which no component marks as advertising`,
    ),
  );
}

function openedHost(value: string): string[] {
  const host = URL.parse(value, website)?.hostname ?? "";
  return isAmazonHost(host) ? [host] : [];
}

function paidAddress(element: Element): URL | undefined {
  const href = attribute(element, "href");
  if (element.tagName !== "a" || !isHtml(element) || href === undefined) return undefined;
  const address = URL.parse(href, website);
  return address && isAmazonHost(address.hostname) ? address : undefined;
}

function pageProblems(content: string): string[] {
  const page = parse(content, { scriptingEnabled: false });
  const html = page.childNodes.find(isElement);
  const language = languageOf((html && attribute(html, "lang")) ?? "");
  const problems: string[] = [];
  let textAbove = "";
  const visit = (node: Node, shown: boolean): void => {
    if ("value" in node && shown) textAbove += node.value;
    if (!isElement(node)) return;
    const address = paidAddress(node);
    if (address) problems.push(...linkFaults(node, address, joinSpaces(textAbove), language));
    problems.push(...addressesOf(node, address));
    const childrenShown = shown && !isHidden(node);
    for (const child of childrenOf(node)) visit(child, childrenShown);
  };
  for (const node of page.childNodes) visit(node, true);
  return problems;
}

/** Every link to Amazon in a finished page that visitors cannot recognise as advertising, or that is not credited. */
export function paidLinksInPages(directory: string): string[] {
  return filesOf(directory, "**/*.html").flatMap((file) =>
    pageProblems(contentOf(directory, file)).map((problem) => `${addressOf(file)}: ${problem}`),
  );
}

/** Every Amazon address in a file that is no page, such as a Markdown copy: nothing there can mark it as advertising. */
export const amazonAddressesInFiles = (directory: string): string[] =>
  textFilesBesidePages(directory).flatMap((file) =>
    [...new Set(amazonHostsIn(contentOf(directory, file)))].map(
      (host) => `${addressOf(file)}: holds the Amazon address ${host}, and this file cannot mark it as advertising`,
    ),
  );
