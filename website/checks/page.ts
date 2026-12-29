import { html, type DefaultTreeAdapterTypes } from "parse5";

export type Node = DefaultTreeAdapterTypes.ChildNode;
export type Element = DefaultTreeAdapterTypes.Element;
type Parent = DefaultTreeAdapterTypes.ParentNode;

export const isElement = (node: Node | Parent): node is Element => "tagName" in node;
export const attribute = (element: Element, name: string): string | undefined =>
  element.attrs.find((candidate) => candidate.name === name)?.value;
export const words = (text = ""): string[] => text.split(/\s+/).filter(Boolean);
export const isHtml = (element: Element): boolean => element.namespaceURI === html.NS.HTML;

const neverShown = new Set(["head", "script", "style", "template", "noscript", "textarea", "title"]);

const isClosed = (element: Element): boolean =>
  element.tagName === "dialog" && attribute(element, "open") === undefined;

function isFolded(element: Element): boolean {
  const parent = element.parentNode;
  return (
    element.tagName !== "summary" &&
    parent !== null &&
    isElement(parent) &&
    parent.tagName === "details" &&
    attribute(parent, "open") === undefined
  );
}

const hiddenByAttribute = (element: Element): boolean =>
  ["hidden", "popover"].some((name) => attribute(element, name) !== undefined) ||
  attribute(element, "aria-hidden")?.toLowerCase() === "true";

export const isHidden = (element: Element): boolean =>
  neverShown.has(element.tagName) || isClosed(element) || isFolded(element) || hiddenByAttribute(element);

export const childrenOf = (node: Node | Parent): Node[] => [
  ...("childNodes" in node ? node.childNodes : []),
  ...("content" in node ? node.content.childNodes : []),
];

export const joinSpaces = (text: string): string => text.replace(/\s+/g, " ").trim();

/** The text of a node that a visitor sees. */
export function visibleText(node: Node): string {
  if ("value" in node) return node.value;
  if (!isElement(node) || isHidden(node)) return "";
  return childrenOf(node)
    .map(visibleText)
    .join("");
}

export const stylesIn = (nodes: Node[]): string[] =>
  nodes.flatMap((node) =>
    isElement(node) && node.tagName === "style"
      ? childrenOf(node).map((text) => ("value" in text ? text.value : ""))
      : stylesIn(childrenOf(node)),
  );
