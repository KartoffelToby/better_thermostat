import { parse } from "parse5";
import { withoutEscapes } from "./escapes";
import { addressOf, contentOf, filesOf, textFilesBesidePages } from "./files";
import { attribute, childrenOf, isElement, type Node } from "./page";

const placeholder = /\[\s*\[\s*PLACEHOLDER\b[^\]]{0,300}/gi;

type Environment = Record<string, string | undefined>;

const isPullRequestOrDevelopPush = ({ GITHUB_EVENT_NAME: event, GITHUB_REF: ref }: Environment): boolean =>
  event === "pull_request" || (event === "push" && ref === "refs/heads/develop");

export function isDeployment(environment: Environment): boolean {
  if (environment.BT_DEPLOY) return true;
  return Boolean(environment.GITHUB_ACTIONS) && !isPullRequestOrDevelopPush(environment);
}

const textIn = (node: Node): string => ("value" in node ? node.value : childrenOf(node).map(textIn).join(""));

const attributesIn = (node: Node): string[] =>
  isElement(node)
    ? [...node.attrs.map(({ name }) => attribute(node, name) ?? ""), ...childrenOf(node).flatMap(attributesIn)]
    : [];

function readablePage(content: string): string[] {
  const nodes = parse(content, { scriptingEnabled: false }).childNodes;
  return [nodes.map(textIn).join(""), ...nodes.flatMap(attributesIn).map(withoutEscapes)];
}

const withoutMarkup = (text: string): string =>
  withoutEscapes(text.replace(/<\/?[a-z][^<>]*>/gi, "").replace(/[*_`~]/g, ""));

const placeholdersAmong = (texts: string[]): string[] => [
  ...new Set(texts.flatMap((text) => text.match(placeholder) ?? []).map((found) => `${found.replace(/\s+/g, " ")}]]`)),
];

export function placeholdersIn(directory: string): string[] {
  const problemsIn = (file: string, read: (content: string) => string[]) =>
    placeholdersAmong(read(contentOf(directory, file))).map((text) => `${addressOf(file)}: ${text}`);
  return [
    ...filesOf(directory, "**/*.html").flatMap((file) => problemsIn(file, readablePage)),
    ...textFilesBesidePages(directory).flatMap((file) => problemsIn(file, (content) => [withoutMarkup(content)])),
  ];
}
